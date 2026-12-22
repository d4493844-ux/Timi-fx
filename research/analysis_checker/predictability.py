#!/usr/bin/env python3
"""
What IS predictable about a synthetic index, measured rather than assumed.

Direction is not predictable; that is settled. But these instruments are generated from a published
specification, so plenty about them is knowable to several decimal places. This measures each property
separately and then answers the question that actually matters, which is a different question:

    Does knowing it convert into expectancy?

The answer turns on one distinction. Knowing the DISTRIBUTION of future prices is not knowing its MEAN. These
are price martingales, so the distribution you can predict perfectly is always centred on today's price.
Trading the index itself can only ever harvest that mean, and the mean is zero. Knowledge of a distribution
becomes money only against something whose PRICE depends on the distribution - a contract - and then the edge
is the gap between the true distribution and what the contract costs. That is `payoff.py`, not a trading rule.

Six properties measured here:

  DIRECTION          R-squared of the next return on recent returns. Expected to be zero.
  VOLATILITY LEVEL   realised volatility against the published figure. Expected to match.
  VOLATILITY MEMORY  R-squared of absolute return on trailing absolute return. Zero for a constant-volatility
                     index, positive for a switching one, which makes it the discriminator between families.
  RANGE CALIBRATION  how often the realised move stays inside the band the published volatility predicts.
  EVENT RATE         measured spike rate against the published one.
  EVENT DIRECTION    share of spikes going the way the specification says.

    python3 research/analysis_checker/predictability.py --symbols R_100,BOOM500,1HZ100V --pages 40
"""
import argparse
import math
import os
import sys
from typing import Dict, List, Optional, Sequence

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import payoff as pf  # noqa: E402


def significant(p_value: float, sims: int, alpha: float = 0.01) -> bool:
    """Whether a permutation p-value clears `alpha`, with the floor the simulation count imposes.

    A permutation test with `sims` draws cannot return a p below 1/(sims+1), so a fixed 0.01 threshold is
    unreachable under about 100 simulations and reports "nothing found" however overwhelming the effect. This
    was a live bug: an R-squared of 0.39 against a chance level of 0.00005 came back as no finding, purely
    because the run used 60 simulations."""
    return p_value <= max(alpha, 1.5 / (sims + 1))

YEAR = 365.0 * 24 * 3600
TICK_SECONDS = {"1HZ": 1.0, "DEFAULT": 2.0}
# Published spike rate (ticks between events) and the direction a spike goes.
EVENTS = {"BOOM300N": (300, +1), "BOOM500": (500, +1), "BOOM1000": (1000, +1),
          "CRASH300N": (300, -1), "CRASH500": (500, -1), "CRASH1000": (1000, -1)}


def tick_seconds(symbol: str) -> float:
    return TICK_SECONDS["1HZ"] if symbol.upper().startswith("1HZ") else TICK_SECONDS["DEFAULT"]


def returns(prices: Sequence[float]) -> np.ndarray:
    p = np.asarray(prices, float)
    return np.diff(p) / p[:-1]


# ---------------------------------------------------------------- 1. direction

def direction_r2(r: np.ndarray, lags: int = 5, sims: int = 400, seed: int = 51) -> Dict:
    """Best in-sample R-squared from predicting the next return with the last `lags` returns.

    In-sample on purpose: it is an upper bound. A model that cannot explain the past cannot predict the
    future, so a near-zero figure here closes the question without any out-of-sample work. The permutation
    null says what R-squared pure noise produces with the same number of parameters."""
    n = len(r) - lags
    if n < 2000:
        raise ValueError("need at least 2000 returns")
    X = np.column_stack([r[lags - k - 1: lags - k - 1 + n] for k in range(lags)] + [np.ones(n)])
    y = r[lags:lags + n]

    def r2(yy: np.ndarray) -> float:
        beta, *_ = np.linalg.lstsq(X, yy, rcond=None)
        resid = yy - X @ beta
        ss = float(((yy - yy.mean()) ** 2).sum())
        return 1.0 - float((resid ** 2).sum()) / ss if ss > 0 else 0.0

    obs = r2(y)
    rng = np.random.default_rng(seed)
    null = np.array([r2(rng.permutation(y)) for _ in range(sims)])
    pv = float((np.sum(null >= obs) + 1) / (sims + 1))
    return {"r2": obs, "null_median": float(np.median(null)), "null_95": float(np.quantile(null, 0.95)),
            "p": pv, "p_floor": 1.0 / (sims + 1), "significant": significant(pv, sims),
            "lags": lags, "n": n, "sims": sims}


# ---------------------------------------------------------------- 2 and 3. volatility

def vol_level(r: np.ndarray, symbol: str, published: Optional[float] = None) -> Dict:
    """Realised annualised volatility against the published figure."""
    sec = tick_seconds(symbol)
    per_tick = float(np.std(np.log1p(r), ddof=1))
    ann = per_tick * math.sqrt(YEAR / sec)
    pub = published if published is not None else pf.VOL.get(symbol.upper())
    return {"per_tick_bps": per_tick * 1e4, "annualised": ann, "published": pub,
            "ratio": (ann / pub) if pub else float("nan"), "tick_seconds": sec}


def step_size(prices: Sequence[float], tol: float = 1e-6) -> Dict:
    """Is the absolute tick move a fixed constant? For Step Index it is, and that changes everything.

    A near-perfect R-squared in vol_memory can mean two completely different things: volatility that
    clusters, or an absolute move that is DETERMINISTIC. The second is far stronger and needs a different
    pricing model, so it has to be told apart rather than labelled as clustering. Step Index moves by exactly
    0.1 each tick, which makes it a simple symmetric random walk with a known step, not a diffusion."""
    p = np.asarray(prices, float)
    d = np.abs(np.diff(p))
    d = d[d > 0]
    if len(d) < 100:
        return {"deterministic": False, "reason": "too few moves"}
    uniq = np.unique(np.round(d, 6))
    med = float(np.median(d))
    share = float((np.abs(d - med) < tol).mean())
    return {"deterministic": share > 0.98, "step": med, "share_at_step": share,
            "distinct_sizes": int(len(uniq)),
            "step_bps": med / float(np.median(p)) * 1e4}


def vol_memory(r: np.ndarray, window: int = 60, sims: int = 400, seed: int = 53) -> Dict:
    """R-squared of |return| on the trailing mean |return|.

    Zero for a constant-volatility index, because absolute returns are then independent. Positive where the
    volatility level itself persists, which is what the Volatility Switch families are built to do. This is
    the one property that separates the families, so it is the one worth measuring carefully."""
    a = np.abs(r)
    cs = np.cumsum(np.r_[0.0, a])
    trail = (cs[window:-1] - cs[:-window - 1]) / window        # ends at t-1, so it never sees a[t]
    y = a[window:]
    n = min(len(trail), len(y))
    trail, y = trail[:n], y[:n]
    if n < 2000:
        raise ValueError("need at least 2000 usable points")
    X = np.column_stack([trail, np.ones(n)])

    def r2(yy: np.ndarray) -> float:
        beta, *_ = np.linalg.lstsq(X, yy, rcond=None)
        ss = float(((yy - yy.mean()) ** 2).sum())
        return 1.0 - float(((yy - X @ beta) ** 2).sum()) / ss if ss > 0 else 0.0

    obs = r2(y)
    rng = np.random.default_rng(seed)
    null = np.array([r2(rng.permutation(y)) for _ in range(sims)])
    pv = float((np.sum(null >= obs) + 1) / (sims + 1))
    return {"r2": obs, "null_95": float(np.quantile(null, 0.95)), "p": pv,
            "p_floor": 1.0 / (sims + 1), "significant": significant(pv, sims),
            "window": window, "n": n, "sims": sims}


def range_calibration(prices: Sequence[float], symbol: str, horizon: int = 60,
                      coverage: float = 0.95) -> Dict:
    """How often the move over `horizon` ticks stays inside the band the published volatility predicts.

    This is the test of whether the specification can be trusted as a pricing input. If the published
    volatility is right, the realised coverage lands on the nominal figure."""
    p = np.asarray(prices, float)
    n = (len(p) - 1) // horizon
    if n < 200:
        raise ValueError(f"need at least {200 * horizon} prices")
    a, b = p[: n * horizon: horizon], p[horizon: n * horizon + 1: horizon]
    lr = np.log(b / a)
    sec = tick_seconds(symbol)
    pub = pf.VOL.get(symbol.upper())
    out = {"windows": n, "horizon": horizon, "nominal": coverage, "published": pub}
    if pub:
        sd = pub * math.sqrt(horizon * sec / YEAR)
        z = pf.norm_cdf  # noqa
        half = sd * 1.959963985
        out["predicted_band_bps"] = half * 1e4
        out["realised_coverage"] = float((np.abs(lr) <= half).mean())
        out["realised_sd_bps"] = float(lr.std(ddof=1) * 1e4)
        out["predicted_sd_bps"] = sd * 1e4
        out["sd_ratio"] = out["realised_sd_bps"] / out["predicted_sd_bps"]
    return out


# ---------------------------------------------------------------- 4 and 5. events

def event_profile(r: np.ndarray, symbol: str, mult: float = 8.0) -> Dict:
    """Spike rate and direction against the published specification."""
    med = float(np.median(np.abs(r)))
    big = np.abs(r) > mult * max(med, 1e-12)
    n_big = int(big.sum())
    spec = EVENTS.get(symbol.upper())
    out = {"spikes": n_big, "ticks": len(r), "mult": mult,
           "measured_every": len(r) / n_big if n_big else float("inf")}
    if spec:
        every, sign = spec
        out["published_every"] = every
        out["rate_ratio"] = out["measured_every"] / every
        if n_big:
            agree = float((np.sign(r[big]) == sign).mean())
            out["direction_agreement"] = agree
            out["published_direction"] = "up" if sign > 0 else "down"
    return out


# ---------------------------------------------------------------- scoring

#  property -> (what it is, whether knowing it creates expectancy, and why)
CONVERTS = {
    "direction": ("the next move", False, "nothing to know: the measurement is zero"),
    "vol_level": ("how big moves are", True, "only through a contract priced off volatility, never the index"),
    "vol_memory": ("whether big moves cluster", True, "same: it changes a contract's fair value, not the index's mean"),
    "range": ("where the price can get to", True, "prices barrier and touch contracts exactly"),
    "event_rate": ("how often spikes come", False, "the rate is known, the timing is not, and timing is what a trade needs"),
    "event_direction": ("which way a spike goes", False, "known perfectly, and exactly offset by the drift between spikes"),
}


def audit(prices: Sequence[float], symbol: str, lags: int = 5, vol_window: int = 60,
          horizon: int = 60, sims: int = 400) -> Dict:
    r = returns(prices)
    out: Dict = {"symbol": symbol, "ticks": len(prices), "errors": {}}
    for key, fn in (("direction", lambda: direction_r2(r, lags, sims)),
                    ("vol_level", lambda: vol_level(r, symbol)),
                    ("step", lambda: step_size(prices)),
                    ("vol_memory", lambda: vol_memory(r, vol_window, sims)),
                    ("range", lambda: range_calibration(prices, symbol, horizon)),
                    ("events", lambda: event_profile(r, symbol))):
        try:
            out[key] = fn()
        except Exception as e:
            out["errors"][key] = str(e)[:80]
    return out


def format_audit(r: Dict) -> str:
    L = [f"PREDICTABILITY  {r['symbol']}   {r['ticks']:,} ticks", ""]
    d = r.get("direction")
    if d:
        L += [f"DIRECTION      R2 = {d['r2']:.6f} from {d['lags']} lags, "
              f"against {d['null_95']:.6f} for shuffled data (p = {d['p']:.4f}, floor {d['p_floor']:.4f})",
              "               " + ("Above chance. Worth a second look." if d["significant"] else
                                   "Nothing. This is in-sample, so it is an upper bound: a model that cannot"
                                   " explain\n               the past will not predict the future."), ""]
    v = r.get("vol_level")
    if v:
        pub = f"{v['published'] * 100:.0f}%" if v.get("published") else "not published"
        ratio = f", ratio {v['ratio']:.4f}" if v.get("ratio") == v.get("ratio") else ""
        L += [f"VOLATILITY     {v['per_tick_bps']:.4f} bps per tick = {v['annualised'] * 100:.2f}% a year "
              f"against {pub}{ratio}",
              "               Knowable to several decimals and constant by construction. The most precisely"
              "\n               predictable quantity in any market you have access to.", ""]
    st = r.get("step")
    if st and st.get("deterministic"):
        L += [f"STEP SIZE      every move is exactly {st['step']:.6g} price units "
              f"({st['step_bps']:.4f} bps), on {st['share_at_step'] * 100:.1f}% of ticks",
              f"               {st['distinct_sizes']} distinct sizes seen. This is NOT a diffusion: it is a "
              f"symmetric random walk",
              "               with a known step, so after N ticks the price cannot have moved more than",
              f"               N x {st['step_bps']:.4f} bps. Barrier probabilities are exact combinatorics, and",
              "               some barriers are reachable with probability exactly zero.", ""]
    m = r.get("vol_memory")
    if m:
        L += [f"VOL MEMORY     R2 = {m['r2']:.5f} on a {m['window']}-tick trailing average, "
              f"chance level {m['null_95']:.5f} (p = {m['p']:.4f}, floor {m['p_floor']:.4f})",
              "               " + ("Volatility clusters here, so the volatility LEVEL is predictable even"
                                   " though\n               direction is not. That is the property the"
                                   " switching families are built on."
                                   if m["significant"] and not (st or {}).get("deterministic") else
                                   "Driven by the fixed step size above, not by clustering: a constant"
                                   " absolute move is\n               predicted perfectly by its own average."
                                   if m["significant"] else
                                   "No clustering: constant volatility, as specified. Absolute returns are"
                                   " independent."), ""]
    g = r.get("range")
    if g and "realised_coverage" in g:
        L += [f"RANGE          over {g['horizon']} ticks the published volatility predicts a "
              f"+/-{g['predicted_band_bps']:.1f} bps band at {g['nominal'] * 100:.0f}%",
              f"               realised coverage {g['realised_coverage'] * 100:.2f}%, "
              f"standard deviation ratio {g['sd_ratio']:.4f}",
              "               " + ("The specification prices the range correctly, so it can be trusted as a"
                                   " pricing input."
                                   if abs(g["sd_ratio"] - 1) < 0.1 else
                                   "The specification does NOT match the realised range. Check the tick"
                                   " interval before\n               trusting any contract priced off it."), ""]
    e = r.get("events")
    if e and "published_every" in e:
        L += [f"EVENTS         one spike every {e['measured_every']:.0f} ticks against a published "
              f"{e['published_every']}, ratio {e['rate_ratio']:.3f}"]
        if "direction_agreement" in e:
            L.append(f"               {e['direction_agreement'] * 100:.1f}% of spikes went "
                     f"{e['published_direction']}, as specified")
        L += ["               The rate and the direction are known exactly. The TIMING is not, and timing is"
              "\n               what a trade needs.", ""]
    elif e:
        L += [f"EVENTS         one move over {e['mult']:g}x the median every {e['measured_every']:.0f} ticks; "
              f"no published rate for this symbol", ""]
    for k, v in r.get("errors", {}).items():
        L.append(f"               {k}: skipped ({v})")
    L += ["", "DOES KNOWING IT MAKE MONEY?", ""]
    for key, (what, ok, why) in CONVERTS.items():
        L.append(f"  {'yes' if ok else ' no':>3}  {what:<32} {why}")
    L += ["", "The pattern: everything predictable here describes the DISTRIBUTION of future prices, and the",
          "distribution is centred on today's price because these are martingales. A distribution you know",
          "perfectly still has a mean of zero, so trading the index cannot harvest it. It becomes money only",
          "against something whose PRICE depends on that distribution, where the edge is the gap between the",
          "true probability and what you are charged. That is payoff.py, and it needs no forecast at all."]
    return "\n".join(L)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", default="R_100,1HZ100V,BOOM500,CRASH500,JD75,stpRNG")
    ap.add_argument("--pages", type=int, default=40)
    ap.add_argument("--lags", type=int, default=5)
    ap.add_argument("--vol-window", type=int, default=60)
    ap.add_argument("--horizon", type=int, default=60)
    ap.add_argument("--sims", type=int, default=400)
    a = ap.parse_args(argv)
    from analysis_checker import tick_scalp as ts
    from analysis_checker import trials
    for sym in [s.strip() for s in a.symbols.split(",") if s.strip()]:
        print(f"{sym}: loading ticks ...", flush=True)
        try:
            p = ts.load_ticks(sym, a.pages)["p"]
        except Exception as e:
            print(f"  skipped: {str(e)[:100]}\n")
            continue
        r = audit(p, sym, a.lags, a.vol_window, a.horizon, a.sims)
        trials.record(f"predictability {sym}", 5)
        print()
        print(format_audit(r))
        print()
    print(trials.line())


if __name__ == "__main__":
    main()
