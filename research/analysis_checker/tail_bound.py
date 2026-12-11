#!/usr/bin/env python3
"""
A calibrated upper bound on the next adverse move, by three methods that check each other.

The risk governor needs one number: how big can the move against you be? Until now that number was a guess,
"twice the worst gap ever measured". This replaces the guess. Three methods, because each fails differently:

  CONFORMAL  (split conformal prediction)
      Order the past adverse moves and take the right order statistic. Guarantees that the next move stays
      under the bound with probability at least 1-alpha, with no assumption about the shape of the
      distribution. Honest and almost assumption-free, but it CANNOT exceed the worst move already seen, and
      coverage above 1 - 1/(n+1) is unreachable: 999 observations for 99.9%.

  EVT  (peaks over threshold, generalized Pareto, Grimshaw profile MLE)
      Fit the tail above a high threshold and extrapolate PAST what has been seen. This is the only method
      that can answer "how bad can it get" rather than "how bad has it got". The price is a fitted model, so
      the answer comes with a bootstrap confidence interval, and the upper end of that interval is what to
      size from. The fitted shape also says whether the tail is bounded at all.

  QUANTILE  (linear quantile regression on the pinball loss, plus bucketed conformal)
      Makes the bound conditional on current conditions, so it widens when volatility is high instead of
      carrying one number for all regimes.

The recommended bound is the largest of the three. Being wrong about the tail is expensive in one direction
only, and the three methods disagree exactly where the data is thin.

    python3 research/analysis_checker/tail_bound.py BOOM500 --side short --coverage 0.999
    python3 research/analysis_checker/tail_bound.py JD75 --horizon 5 --pages 60

Exchangeability note: conformal's guarantee assumes the past and future moves are exchangeable. Volatility
clusters, so that is only approximately true; the bucketed version below is the partial repair. Treat every
figure here as a good estimate, not a promise.
"""
import argparse
import os
import sys
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# ---------------------------------------------------------------- data shaping

def adverse_moves(prices: Sequence[float], horizon: int = 1, side: str = "short") -> np.ndarray:
    """Worst move AGAINST the position over the next `horizon` ticks, from every point, in bps.

    side='short' means a rise hurts, so the worst adverse move is the highest price reached. Returns
    non-negative numbers: 0 when the market only moved in your favour."""
    p = np.asarray(prices, float)
    n = len(p) - horizon
    if n < 2:
        raise ValueError("not enough prices for this horizon")
    win = np.lib.stride_tricks.sliding_window_view(p[1:], horizon)[:n]
    base = p[:n]
    worst = win.max(axis=1) if side == "short" else win.min(axis=1)
    move = (worst - base) / base if side == "short" else (base - worst) / base
    return np.maximum(move, 0.0) * 1e4


def realized_vol(prices: Sequence[float], window: int = 60) -> np.ndarray:
    """Trailing volatility in bps per tick, aligned so index i uses only prices up to i."""
    p = np.asarray(prices, float)
    r = np.zeros(len(p))
    r[1:] = np.diff(p) / p[:-1]
    cs, cs2 = np.cumsum(np.r_[0.0, r]), np.cumsum(np.r_[0.0, r * r])
    out = np.full(len(p), np.nan)
    m = (cs[window:] - cs[:-window]) / window
    out[window - 1:] = np.sqrt(np.maximum((cs2[window:] - cs2[:-window]) / window - m * m, 0.0)) * 1e4
    return out


# ---------------------------------------------------------------- conformal

def conformal_bound(scores: Sequence[float], coverage: float = 0.99) -> Dict:
    """Split-conformal one-sided upper bound. Distribution-free: the next score stays below it with
    probability at least `coverage`, if past and future are exchangeable."""
    s = np.sort(np.asarray(scores, float))
    n = len(s)
    if n < 20:
        raise ValueError("need at least 20 observations")
    max_cov = n / (n + 1.0)
    k = int(np.ceil((n + 1) * coverage))
    if k > n:
        return {"bound_bps": float("inf"), "n": n, "max_coverage": max_cov, "reachable": False,
                "note": f"{coverage:.4g} coverage needs {int(np.ceil(coverage / (1 - coverage)))} observations; have {n}"}
    return {"bound_bps": float(s[k - 1]), "n": n, "max_coverage": max_cov, "reachable": True,
            "observed_max": float(s[-1]), "rank": k}


def bucketed_conformal(scores: Sequence[float], feature: Sequence[float], coverage: float = 0.99,
                       buckets: int = 3) -> Dict:
    """Mondrian conformal: the same guarantee applied within volatility buckets, so the bound adapts.
    Rows where the feature is unknown are dropped."""
    s, f = np.asarray(scores, float), np.asarray(feature, float)
    ok = np.isfinite(f) & np.isfinite(s)
    s, f = s[ok], f[ok]
    if len(s) < 20 * buckets:
        raise ValueError(f"need at least {20 * buckets} usable observations")
    edges = np.quantile(f, np.linspace(0, 1, buckets + 1))
    edges[0], edges[-1] = -np.inf, np.inf
    out = []
    for i in range(buckets):
        m = (f >= edges[i]) & (f < edges[i + 1])
        if m.sum() >= 20:
            r = conformal_bound(s[m], coverage)
            out.append({"bucket": i + 1, "vol_from_bps": float(edges[i]) if np.isfinite(edges[i]) else float(f.min()),
                        "vol_to_bps": float(edges[i + 1]) if np.isfinite(edges[i + 1]) else float(f.max()),
                        "n": r["n"], "bound_bps": r["bound_bps"], "reachable": r["reachable"]})
    live = [b["bound_bps"] for b in out if np.isfinite(b["bound_bps"])]
    return {"buckets": out, "worst_bucket_bps": float(max(live)) if live else float("inf")}


# ---------------------------------------------------------------- EVT

def _gpd_fit(y: np.ndarray) -> Tuple[float, float]:
    """Generalized Pareto MLE on exceedances, by Grimshaw's reparameterization theta = xi / sigma.
    For a fixed theta the shape has a closed form, so this is a one-dimensional search. Returns (xi, sigma)."""
    y = np.asarray(y, float)
    y = y[y > 0]
    n = len(y)
    if n < 15:
        raise ValueError("need at least 15 exceedances to fit a tail")
    ymax = y.max()
    lo, hi = -1.0 / ymax + 1e-12, 10.0 / np.mean(y)

    def prof(theta: np.ndarray) -> np.ndarray:
        with np.errstate(invalid="ignore", divide="ignore"):
            xi = np.array([np.mean(np.log1p(t * y)) for t in np.atleast_1d(theta)])
            val = np.where((np.atleast_1d(theta) != 0) & (xi / np.atleast_1d(theta) > 0),
                           -n * (np.log(np.abs(xi / np.atleast_1d(theta))) + xi + 1.0), -np.inf)
        return np.where(np.isfinite(val), val, -np.inf)

    grid = np.r_[np.linspace(lo, -1e-9, 400), np.linspace(1e-9, hi, 600)]
    best = grid[int(np.argmax(prof(grid)))]
    step = (hi - lo) / 1000.0
    for _ in range(60):                                   # golden-section style local refinement
        cand = np.array([best - step, best, best + step])
        cand = cand[(cand > lo) & (cand < hi)]
        best = cand[int(np.argmax(prof(cand)))]
        step *= 0.75
    xi = float(np.mean(np.log1p(best * y)))
    return xi, float(xi / best)


def _gpd_quantile(u: float, xi: float, sigma: float, zeta: float, coverage: float) -> float:
    """Quantile of the full distribution at `coverage`, from a tail fitted above threshold u.
    zeta is the share of observations that exceed u."""
    tail = 1.0 - coverage
    if tail <= 0:
        return float("inf")
    if tail >= zeta:                                      # inside the body: the tail fit does not apply
        return float("nan")
    ratio = tail / zeta
    if abs(xi) < 1e-8:
        return float(u + sigma * np.log(1.0 / ratio))
    return float(u + (sigma / xi) * (ratio ** (-xi) - 1.0))


def pick_threshold(scores: Sequence[float], target_exceed: int = 300) -> float:
    """Threshold for the tail fit, chosen to leave about `target_exceed` exceedances.

    Counted from the top, so it is unaffected by how much of the sample is a flat zero.

    This matters more than anything else in the module. Boom and Crash spend almost every tick moving in one
    direction, so for a position on the other side the adverse move is exactly zero most of the time. A plain
    95th-percentile threshold then lands ON zero, the "exceedances" become a mixture of ordinary noise and
    genuine spikes, and the fitted tail is meaningless. Counting from the top instead puts the threshold inside
    the real tail whatever share of the sample is a flat zero."""
    s = np.sort(np.asarray(scores, float))
    s = s[np.isfinite(s)]
    k = int(min(max(target_exceed, 15), len(s) - 1))
    u = float(s[-(k + 1)])
    pos = s[s > 0]
    if len(pos) >= 30:                      # never sit below the body of the non-zero moves
        u = max(u, float(np.median(pos)))
    return u


def evt_bound(scores: Sequence[float], coverage: float = 0.999, threshold_q: Optional[float] = None,
              target_exceed: int = 300, sims: int = 400, seed: int = 23, stability: bool = True,
              min_n: int = 200) -> Dict:
    """Peaks-over-threshold bound, with a bootstrap confidence interval and a threshold-stability check.

    Size from `ci_high`, not `bound_bps`: the point estimate is the middle of a range and the tail is where the
    data is thinnest. If `threshold_spread` is large the fit is not trustworthy at all, whatever the CI says."""
    s = np.asarray(scores, float)
    s = s[np.isfinite(s)]
    if len(s) < min_n:
        raise ValueError(f"need at least {min_n} observations for a tail fit, have {len(s)}")
    u = float(np.quantile(s, threshold_q)) if threshold_q is not None else pick_threshold(s, target_exceed)
    exc = s[s > u] - u
    if len(exc) < 15:
        raise ValueError(f"threshold {u:.3g} leaves only {len(exc)} exceedances")
    xi, sigma = _gpd_fit(exc)
    zeta = len(exc) / len(s)
    point = _gpd_quantile(u, xi, sigma, zeta, coverage)
    rng = np.random.default_rng(seed)
    boots = np.empty(sims)
    for i in range(sims):
        try:
            xb, sb = _gpd_fit(rng.choice(exc, size=len(exc), replace=True))
            boots[i] = _gpd_quantile(u, xb, sb, zeta, coverage)
        except Exception:
            boots[i] = np.nan
    boots = boots[np.isfinite(boots)]
    out = {"bound_bps": point, "xi": xi, "sigma": sigma, "threshold_bps": u, "n_exceedances": len(exc),
           "observed_max": float(s.max()), "coverage": coverage, "zeta": zeta,
           "ci_low": float(np.quantile(boots, 0.025)) if len(boots) else float("nan"),
           "ci_high": float(np.quantile(boots, 0.975)) if len(boots) else float("nan"),
           "tail_bounded": xi < 0, "hard_ceiling_bps": float(u - sigma / xi) if xi < 0 else None,
           "boot_ok": len(boots)}
    if stability:
        alt = []
        # The standard check is that the fit holds up as the threshold is pushed HIGHER (fewer exceedances).
        # Scanning lower drops below the tail into ordinary noise and always looks unstable, which says nothing.
        for k in (target_exceed, target_exceed // 2, target_exceed // 3, target_exceed // 6):
            try:
                r = evt_bound(s, coverage, None, max(k, 20), sims=0, stability=False)
                alt.append((r["n_exceedances"], r["bound_bps"], r["xi"]))
            except Exception:
                continue
        seen, uniq = set(), []
        for n_exc, b, x in alt:                     # the floor in pick_threshold can clamp several scans to one
            if n_exc not in seen and np.isfinite(b):
                seen.add(n_exc)
                uniq.append((n_exc, b, x))
        vals = [b for _, b, _ in uniq]
        out["threshold_scan"] = uniq
        out["distinct_fits"] = len(uniq)
        if len(vals) > 1:
            out["threshold_spread"] = float(max(vals) / max(min(vals), 1e-9))
            out["stable"] = bool(out["threshold_spread"] < 1.5)
        else:
            out["threshold_spread"] = float("nan")
            out["stable"] = None                    # not stable, not unstable: untested
    return out


# ---------------------------------------------------------------- quantile regression

def quantile_regression(X: Sequence[Sequence[float]], y: Sequence[float], tau: float = 0.99,
                        iters: int = 4000, lr: float = 0.5, seed: int = 5) -> np.ndarray:
    """Linear fit minimising the pinball loss, by subgradient descent. Returns coefficients with the
    intercept first. Features are standardised internally, so the coefficients come back on the raw scale."""
    X = np.atleast_2d(np.asarray(X, float))
    y = np.asarray(y, float)
    if X.shape[0] != len(y):
        X = X.T
    mu, sd = X.mean(axis=0), np.where(X.std(axis=0) > 0, X.std(axis=0), 1.0)
    Z = np.c_[np.ones(len(y)), (X - mu) / sd]
    w = np.zeros(Z.shape[1])
    w[0] = float(np.quantile(y, tau))
    for i in range(iters):
        resid = y - Z @ w
        g = -Z.T @ np.where(resid >= 0, tau, tau - 1.0) / len(y)
        w -= (lr / (1.0 + i / 200.0)) * g
    raw = np.empty_like(w)
    raw[1:] = w[1:] / sd
    raw[0] = w[0] - float(np.sum(w[1:] * mu / sd))
    return raw


def quantile_bound(scores: Sequence[float], feature: Sequence[float], coverage: float = 0.99,
                   positive_only: bool = True) -> Dict:
    """Conditional bound: the `coverage` quantile of the adverse move given current volatility.

    With positive_only (the default) the fit uses only ticks where an adverse move actually happened, so the
    answer reads "given the market moves against me, how far". Fitting through the mass of zeros instead just
    returns zero on Boom and Crash."""
    s, f = np.asarray(scores, float), np.asarray(feature, float)
    ok = np.isfinite(s) & np.isfinite(f)
    s, f = s[ok], f[ok]
    rate = float((s > 0).mean()) if len(s) else 0.0
    if positive_only:
        m = s > 0
        s, f = s[m], f[m]
    if len(s) < 100:
        raise ValueError("need at least 100 usable observations")
    w = quantile_regression(f.reshape(-1, 1), s, coverage)
    fit = w[0] + w[1] * f
    hi_vol = float(np.quantile(f, 0.95))
    return {"intercept_bps": float(w[0]), "slope_per_vol_bps": float(w[1]),
            "bound_at_typical_bps": float(w[0] + w[1] * float(np.median(f))),
            "bound_at_high_vol_bps": float(w[0] + w[1] * hi_vol),
            "hit_rate": float((s <= fit).mean()), "target_hit_rate": coverage, "n": len(s),
            "positive_only": positive_only, "adverse_rate": rate}


def conditional_bound(scores: Sequence[float], coverage: float = 0.99, sims: int = 300) -> Dict:
    """How big is the adverse move GIVEN that one happens.

    On Boom and Crash a short sees nothing on about 99.8% of ticks, so an unconditional 99.9% quantile lands
    in the small end of the spike distribution and understates what a spike costs. Sizing has to survive the
    spike that actually arrives, so the honest question is conditional on arrival. Conformal on the positive
    moves alone answers it with a guarantee; EVT on the same set extrapolates past the largest seen."""
    s = np.asarray(scores, float)
    pos = s[np.isfinite(s) & (s > 0)]
    out: Dict = {"n_adverse": len(pos), "adverse_rate": float((s > 0).mean()),
                 "observed_max": float(pos.max()) if len(pos) else float("nan"), "coverage": coverage}
    if len(pos) < 20:
        out["note"] = f"only {len(pos)} adverse moves; fetch more tick history"
        return out
    out["conformal"] = conformal_bound(pos, coverage)
    out["max_coverage"] = len(pos) / (len(pos) + 1.0)
    try:
        out["evt"] = evt_bound(pos, coverage, target_exceed=max(30, len(pos) // 3), sims=sims, min_n=120)
        out["evt_thin"] = len(pos) < 300
    except Exception as e:
        out["evt_error"] = str(e)[:90]
    return out


# ---------------------------------------------------------------- combine

def combined_bound(prices: Sequence[float], horizon: int = 1, side: str = "short", coverage: float = 0.999,
                   evt_coverage: float = 0.9999, vol_window: int = 60, sims: int = 400) -> Dict:
    """Runs all three methods on one price series and recommends the largest bound."""
    p = np.asarray(prices, float)
    s = adverse_moves(p, horizon, side)
    vol = realized_vol(p, vol_window)[:len(s)]
    rate = float((s > 0).mean())
    out: Dict = {"n": len(s), "horizon": horizon, "side": side, "observed_max_bps": float(s.max()),
                 "coverage": coverage, "evt_coverage": evt_coverage, "adverse_rate": rate,
                 "coverage_in_point_mass": coverage < 1.0 - rate, "errors": {}}
    for name, fn in (("conformal", lambda: conformal_bound(s, coverage)),
                     ("evt", lambda: evt_bound(s, evt_coverage, sims=sims)),
                     ("bucketed", lambda: bucketed_conformal(s, vol, coverage)),
                     ("quantile", lambda: quantile_bound(s, vol, min(coverage, 0.99))),
                     ("conditional", lambda: conditional_bound(s, min(coverage, 0.99), sims))):
        try:
            out[name] = fn()
        except Exception as e:
            out["errors"][name] = str(e)[:90]
    cands: Dict[str, float] = {}
    in_mass = out["coverage_in_point_mass"]
    if not in_mass and "conformal" in out and np.isfinite(out["conformal"]["bound_bps"]):
        cands["conformal"] = out["conformal"]["bound_bps"]
    if not in_mass and "bucketed" in out and np.isfinite(out["bucketed"]["worst_bucket_bps"]):
        cands["bucketed conformal"] = out["bucketed"]["worst_bucket_bps"]
    if "evt" in out and np.isfinite(out["evt"].get("ci_high", np.nan)):
        st = out["evt"].get("stable")
        cands["evt (upper CI)" if st else ("evt (upper CI, UNTESTED fit)" if st is None
                                           else "evt (upper CI, UNSTABLE fit)")] = out["evt"]["ci_high"]
    q = out.get("quantile")
    if q and q["n"] >= 300 and q["slope_per_vol_bps"] >= 0:
        cands["quantile at high vol"] = q["bound_at_high_vol_bps"]
    elif q:
        out["quantile_rejected"] = (f"{q['n']} points" if q["n"] < 300 else "") + \
                                   (" and " if q["n"] < 300 and q["slope_per_vol_bps"] < 0 else "") + \
                                   ("a negative volatility slope, which contradicts the mechanism"
                                    if q["slope_per_vol_bps"] < 0 else "")
    c = out.get("conditional", {})
    if c.get("conformal") and np.isfinite(c["conformal"]["bound_bps"]):
        cands["conformal, given a spike hits"] = c["conformal"]["bound_bps"]
    if c.get("evt") and np.isfinite(c["evt"].get("ci_high", np.nan)):
        cands["evt upper CI, given a spike hits"] = c["evt"]["ci_high"]
    if c.get("evt") and c["evt"].get("hard_ceiling_bps"):
        cands["fitted hard ceiling"] = c["evt"]["hard_ceiling_bps"]
    out["candidates_bps"] = cands
    if cands:
        src = max(cands, key=lambda k: cands[k])
        out["recommended_bps"] = float(cands[src])
        out["recommended_from"] = src
        out["safety_vs_observed"] = float(cands[src] / max(out["observed_max_bps"], 1e-9))
    return out


def format_bound(r: Dict, symbol: str = "") -> str:
    L = [f"TAIL BOUND{('  ' + symbol) if symbol else ''}",
         f"{r['n']:,} observations, adverse move over {r['horizon']} tick(s) for a {r['side']} position.",
         f"Worst move actually seen: {r['observed_max_bps']:.1f} bps. "
         f"The market moved against you on {r['adverse_rate'] * 100:.2f}% of ticks.", ""]
    if r.get("coverage_in_point_mass"):
        need = 1.0 - r["adverse_rate"]
        L += [f"WARNING: {r['coverage'] * 100:.2f}% coverage sits inside the {(1 - r['adverse_rate']) * 100:.2f}% of ticks that",
              f"  moved in your favour, so a conformal bound at that level is legitimately near zero and tells you nothing.",
              f"  Use coverage above {need * 100:.3f}% to reach the actual tail, or read the EVT and quantile figures instead.", ""]
    c = r.get("conformal")
    if c:
        L += [f"CONFORMAL  {r['coverage'] * 100:.1f}% coverage: {c['bound_bps']:.1f} bps"
              + ("" if c["reachable"] else "  (NOT REACHABLE with this much data)"),
              f"  Distribution-free and guaranteed, but it can never exceed {c.get('observed_max', float('nan')):.1f} bps,",
              f"  and with {c['n']:,} observations the highest coverage obtainable at all is {c['max_coverage'] * 100:.2f}%.", ""]
    e = r.get("evt")
    if e:
        shape = (f"bounded tail (shape {e['xi']:+.3f}): the fit implies a hard ceiling near {e['hard_ceiling_bps']:.0f} bps"
                 if e["tail_bounded"] else
                 f"heavy, unbounded tail (shape {e['xi']:+.3f}): arbitrarily large moves are possible")
        L += [f"EVT  {e['coverage'] * 100:.2f}% bound: {e['bound_bps']:.1f} bps, 95% CI [{e['ci_low']:.1f}, {e['ci_high']:.1f}]",
              f"  Fitted above {e['threshold_bps']:.1f} bps on {e['n_exceedances']:,} exceedances. {shape}.",
              f"  This is the only figure here that can exceed what has been seen. Size from the upper CI, {e['ci_high']:.1f} bps."]
        if "threshold_scan" in e:
            scan = ", ".join(f"{n} exc -> {b:.1f}" for n, b, _ in e["threshold_scan"] if np.isfinite(b))
            if e.get("stable") is None:
                L.append(f"  Threshold scan: only one distinct fit was possible ({scan}), so stability was NOT TESTED. "
                         f"That is not the same as stable.")
            else:
                L.append(f"  Threshold scan ({scan}): spread {e['threshold_spread']:.2f}x. "
                         + ("Stable, so the fit is usable." if e["stable"]
                            else "NOT STABLE: the answer moves with the threshold, so read it as an order of magnitude."))
        L.append("")
    b = r.get("bucketed")
    if b:
        L.append("BUCKETED CONFORMAL (same guarantee, split by trailing volatility)")
        for x in b["buckets"]:
            L.append(f"  vol {x['vol_from_bps']:.2f} to {x['vol_to_bps']:.2f} bps/tick: {x['n']:,} obs, "
                     f"bound {x['bound_bps']:.1f} bps" + ("" if x["reachable"] else " (not reachable)"))
        L.append("")
    q = r.get("quantile")
    if q:
        L += [f"QUANTILE REGRESSION  {q['n']:,} obs"
              + (" (only ticks where the market did move against you)" if q.get("positive_only") else "")
              + f", slope {q['slope_per_vol_bps']:+.2f} bps of adverse move per bps/tick of volatility",
              f"  bound at typical volatility {q['bound_at_typical_bps']:.1f} bps, at high volatility "
              f"{q['bound_at_high_vol_bps']:.1f} bps",
              f"  achieved hit rate {q['hit_rate'] * 100:.1f}% against a {q['target_hit_rate'] * 100:.1f}% target"
              + ("  (under target: treat as indicative)" if q["hit_rate"] < q["target_hit_rate"] - 0.02 else ""), ""]
    c = r.get("conditional")
    if c and c.get("n_adverse", 0) >= 20:
        L += [f"GIVEN A SPIKE HITS YOU  ({c['n_adverse']:,} adverse moves out of {r['n']:,} ticks, "
              f"1 in {1 / max(c['adverse_rate'], 1e-12):.0f})",
              "  This is the number that matters for sizing: an unconditional quantile is dominated by the ticks",
              "  where nothing happened, so it understates the move you are actually exposed to.",
              f"  conformal at {c['coverage'] * 100:.0f}% of spikes: {c['conformal']['bound_bps']:.1f} bps "
              f"(highest coverage reachable with {c['n_adverse']:,} spikes is {c['max_coverage'] * 100:.2f}%)"]
        if c.get("evt"):
            e2 = c["evt"]
            L.append(f"  EVT on the spikes: {e2['bound_bps']:.1f} bps, 95% CI [{e2['ci_low']:.1f}, {e2['ci_high']:.1f}]"
                     + (f", fitted hard ceiling {e2['hard_ceiling_bps']:.1f} bps" if e2.get("hard_ceiling_bps") else ""))
            if c.get("evt_thin"):
                L.append("  Thin: under 300 spikes, so this fit is indicative. More tick history would firm it up.")
        elif c.get("evt_error"):
            L.append(f"  EVT on the spikes: skipped ({c['evt_error']})")
        if c["conformal"]["bound_bps"] >= c["observed_max"] - 1e-9:
            L.append(f"  The conformal figure has hit its ceiling: at {c['n_adverse']:,} spikes the {c['coverage'] * 100:.0f}% "
                     f"bound IS the largest spike seen, so it cannot tell you about anything worse.")
        need = int(np.ceil(1.0 / max(c["adverse_rate"], 1e-12) * 600 / 2000))
        L += [f"  For a firmer answer fetch about {max(need, 1)}x more tick history (--pages), which would give "
              f"roughly 600 spikes.", ""]
    elif c:
        L += [f"GIVEN A SPIKE HITS YOU: {c.get('note', 'not available')}", ""]
    if "quantile_rejected" in r:
        L += [f"Quantile regression EXCLUDED from the recommendation: {r['quantile_rejected']}.", ""]
    for k, v in r.get("errors", {}).items():
        L.append(f"  {k}: skipped ({v})")
    if r.get("candidates_bps"):
        L += ["", "CANDIDATES"] + [f"  {k:<36} {v:>8.1f} bps" for k, v in
                                   sorted(r["candidates_bps"].items(), key=lambda kv: -kv[1])]
    if "recommended_bps" in r:
        L += ["", "RECOMMENDED BOUND FOR SIZING: "
                  f"{r['recommended_bps']:.1f} bps   (from {r['recommended_from']})",
              f"  That is {r['safety_vs_observed']:.2f}x the worst move in this sample. Compare with the old guess of 2.00x.",
              "  Pass it to the risk governor:",
              f"    risk_governor.py SYMBOL:SIDE --equity N --gap-bps {r['recommended_bps']:.1f} --safety 1.0"]
    L += ["", "The conformal figures are guaranteed only if past and future moves are exchangeable. Volatility clusters,",
          "so that holds approximately; the bucketed version is the partial repair. EVT extrapolates, so it carries",
          "model risk instead. They are shown together because they fail in different directions."]
    return "\n".join(L)


# ---------------------------------------------------------------- CLI

def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("symbol", help="Deriv symbol, e.g. BOOM500, or a path to a price CSV")
    ap.add_argument("--side", default="short", choices=["short", "long"], help="which direction hurts you")
    ap.add_argument("--horizon", type=int, default=1, help="ticks of exposure; 1 is the single-tick gap")
    ap.add_argument("--coverage", type=float, default=0.99, help="coverage for the conformal and quantile bounds")
    ap.add_argument("--evt-coverage", type=float, default=0.999, help="coverage for the extrapolated EVT bound")
    ap.add_argument("--pages", type=int, default=40, help="pages of tick history to fetch")
    ap.add_argument("--vol-window", type=int, default=60)
    ap.add_argument("--sims", type=int, default=400, help="bootstrap refits for the EVT confidence interval")
    a = ap.parse_args(argv)
    if os.path.exists(a.symbol):
        arr = np.loadtxt(a.symbol, delimiter=",", skiprows=1)
        p = arr[:, 1] if arr.ndim > 1 else arr
    else:
        from analysis_checker import tick_scalp as ts
        print(f"loading {a.pages} pages of {a.symbol} ticks ...", flush=True)
        p = ts.load_ticks(a.symbol, a.pages)["p"]
    r = combined_bound(p, a.horizon, a.side, a.coverage, a.evt_coverage, a.vol_window, a.sims)
    print()
    print(format_bound(r, a.symbol))


if __name__ == "__main__":
    main()
