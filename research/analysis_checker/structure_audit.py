#!/usr/bin/env python3
"""
The families I closed too early: Drift Switching, Trek, Skew Step, DEX, Daily Reset, Range Break.

Deriv markets these as having real structure. Drift Switching is sold on shifts you can anticipate, Trek on a
built-in directional bias, Skew Step on asymmetric step probabilities. A cryptographically secure generator
makes the next tick unpredictable; it does NOT make the resulting process driftless. Those are separate
claims, and only the second one would close these families.

So this does not run another grid of indicators. It asks the three questions that decide it:

  DRIFT        Is the average move actually zero? If it is, the process is a fair game, every entry and exit
               rule has zero expectancy by the optional stopping theorem, and the family is closed whatever
               its internal structure. If it is not zero, the only remaining question is the spread.
  REGIME       Overall drift can be zero while each regime has a tradable drift of its own. The state is
               taken from trailing data only, the return measured forward, and a permutation null says
               whether any state's drift beats chance.
  STEP SHAPE   For the step families, the actual distribution of tick moves: the up and down probabilities
               and sizes, and whether the asymmetry nets to zero, which is exactly what Skew Step claims.

    python3 research/analysis_checker/structure_audit.py DSI10 --spread-bps 2
    python3 research/analysis_checker/structure_audit.py --symbols DSI10,DSI20,DEX600UP --pages 40

Get the real symbol codes from your own account before running this; the names here are guesses and a wrong
code just fails the fetch. The Active Symbols call lists what you can actually trade.
"""
import argparse
import os
import sys
from typing import Dict, List, Optional, Sequence

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CANDIDATES = ["DSI10", "DSI20", "DSI30", "TREK100UP", "TREK100DOWN",
              "SKEWSTEP80", "SKEWSTEP90", "DEX600UP", "DEX600DOWN", "RB100", "RB200"]


# ---------------------------------------------------------------- 1. drift

def block_returns(prices: Sequence[float], hold: int) -> np.ndarray:
    """Non-overlapping hold-period simple returns, so the sample points are independent and the standard
    error is honest. Overlapping windows would understate it."""
    p = np.asarray(prices, float)
    n = (len(p) - 1) // hold
    if n < 30:
        raise ValueError(f"need at least {30 * hold + 1} prices for a {hold}-tick hold, have {len(p)}")
    a, b = p[: n * hold: hold], p[hold: n * hold + 1: hold]
    return b / a - 1.0


def drift_test(prices: Sequence[float], hold: int = 5, spread_bps: float = 2.0) -> Dict:
    """Is the average move zero? The one measurement that can close a family outright."""
    r = block_returns(prices, hold) * 1e4
    n = len(r)
    mean, se = float(r.mean()), float(r.std(ddof=1) / np.sqrt(n))
    t = mean / se if se > 0 else 0.0
    net = mean - spread_bps
    return {"trades": n, "hold": hold, "gross_bps": mean, "se_bps": se, "t": t,
            "ci_low": mean - 1.96 * se, "ci_high": mean + 1.96 * se,
            "spread_bps": spread_bps, "net_bps": net, "net_significant": net - 1.96 * se > 0,
            "drift_detected": abs(t) > 3.0,
            "detectable_bps": 1.96 * se}


# ---------------------------------------------------------------- 2. regimes

def states_from_past(prices: Sequence[float], lookback: int, z: float = 0.5) -> np.ndarray:
    """-1, 0 or +1 per tick, from the trailing return scaled by trailing volatility.

    Everything here ends at t, so a state label never sees its own future. A test asserts that rewriting the
    price series after a point leaves every earlier label unchanged."""
    p = np.asarray(prices, float)
    r = np.zeros(len(p))
    r[1:] = np.diff(p) / p[:-1]
    cs, cs2 = np.cumsum(np.r_[0.0, r]), np.cumsum(np.r_[0.0, r * r])
    out = np.zeros(len(p))
    m = (cs[lookback:] - cs[:-lookback]) / lookback
    v = np.sqrt(np.maximum((cs2[lookback:] - cs2[:-lookback]) / lookback - m * m, 0.0))
    with np.errstate(invalid="ignore", divide="ignore"):
        zz = np.where(v > 0, m * np.sqrt(lookback) / np.where(v > 0, v, 1.0), 0.0)
    out[lookback - 1:] = np.where(zz > z, 1.0, np.where(zz < -z, -1.0, 0.0))
    out[:lookback - 1] = np.nan
    return out


def regime_test(prices: Sequence[float], lookback: int = 120, horizon: int = 20, z: float = 0.5,
                sims: int = 2000, seed: int = 41) -> Dict:
    """Forward return conditional on the trailing state, against a permutation null on the state labels."""
    p = np.asarray(prices, float)
    st = states_from_past(p, lookback, z)
    n = len(p) - horizon
    idx = np.arange(lookback - 1, n, horizon)                 # non-overlapping forward windows
    idx = idx[np.isfinite(st[idx])]
    if len(idx) < 150:
        raise ValueError(f"only {len(idx)} independent windows; fetch more ticks")
    fwd = (p[idx + horizon] / p[idx] - 1.0) * 1e4
    lab = st[idx]
    per = {}
    for s in (-1.0, 0.0, 1.0):
        m = lab == s
        if m.sum() >= 30:
            per[int(s)] = {"n": int(m.sum()), "mean_bps": float(fwd[m].mean()),
                           "se_bps": float(fwd[m].std(ddof=1) / np.sqrt(m.sum()))}
    if not per:
        raise ValueError("no state had enough observations")
    obs = max(abs(v["mean_bps"]) for v in per.values())
    rng = np.random.default_rng(seed)
    null = np.empty(sims)
    for i in range(sims):
        sh = rng.permutation(lab)
        null[i] = max((abs(fwd[sh == s].mean()) for s in per if (sh == s).sum() >= 30), default=0.0)
    return {"windows": len(idx), "lookback": lookback, "horizon": horizon, "per_state": per,
            "max_abs_bps": obs, "p": float((np.sum(null >= obs) + 1) / (sims + 1)),
            "null_95_bps": float(np.quantile(null, 0.95))}


# ---------------------------------------------------------------- 3. step shape

def step_profile(prices: Sequence[float], tol: float = 1e-9) -> Dict:
    """The actual distribution of single-tick moves, and whether the up and down sides net to zero.

    For Skew Step the claim is 80 or 90 percent small moves against 10 or 20 percent large ones. A skew that
    nets to zero is a shape, not an edge; one that does not net to zero is a drift."""
    p = np.asarray(prices, float)
    d = np.diff(p)
    r = d / p[:-1]
    up, dn = r[r > tol], r[r < -tol]
    n = len(r)
    out = {"ticks": n, "p_up": len(up) / n, "p_down": len(dn) / n, "p_flat": 1.0 - (len(up) + len(dn)) / n,
           "mean_up_bps": float(up.mean() * 1e4) if len(up) else 0.0,
           "mean_down_bps": float(dn.mean() * 1e4) if len(dn) else 0.0,
           "mean_bps": float(r.mean() * 1e4), "se_bps": float(r.std(ddof=1) / np.sqrt(n) * 1e4)}
    out["expected_up_bps"] = out["p_up"] * out["mean_up_bps"]
    out["expected_down_bps"] = out["p_down"] * out["mean_down_bps"]
    out["imbalance_bps"] = out["expected_up_bps"] + out["expected_down_bps"]
    sizes = np.unique(np.round(np.abs(d), 6))
    out["distinct_step_sizes"] = int(len(sizes))
    out["step_sizes"] = [float(x) for x in sizes[:8]]
    out["is_stepwise"] = len(sizes) <= 12
    return out


# ---------------------------------------------------------------- combine

def audit(prices: Sequence[float], hold: int = 5, spread_bps: float = 2.0, lookback: int = 120,
          horizon: int = 20, sims: int = 2000) -> Dict:
    out: Dict = {"n_ticks": len(prices), "errors": {}}
    for name, fn in (("drift", lambda: drift_test(prices, hold, spread_bps)),
                     ("regime", lambda: regime_test(prices, lookback, horizon, sims=sims)),
                     ("steps", lambda: step_profile(prices))):
        try:
            out[name] = fn()
        except Exception as e:
            out["errors"][name] = str(e)[:90]
    d, rg = out.get("drift"), out.get("regime")
    if d and d["net_significant"]:
        out["verdict"] = "DRIFT BEATS THE SPREAD"
    elif rg and rg["p"] <= 0.01 and d and rg["max_abs_bps"] > d["spread_bps"]:
        out["verdict"] = "REGIME DRIFT WORTH A SECOND LOOK"
    elif d and not d["drift_detected"]:
        out["verdict"] = "CLOSED: no drift found"
    else:
        out["verdict"] = "DRIFT PRESENT BUT SMALLER THAN THE SPREAD"
    return out


def format_audit(r: Dict, symbol: str = "", spread_bps: float = 2.0) -> str:
    L = [f"STRUCTURE AUDIT{('  ' + symbol) if symbol else ''}   {r['n_ticks']:,} ticks", ""]
    d = r.get("drift")
    if d:
        L += [f"1. DRIFT   {d['trades']:,} independent {d['hold']}-tick holds",
              f"   gross {d['gross_bps']:+.4f} bps per hold, 95% CI [{d['ci_low']:+.4f}, {d['ci_high']:+.4f}], t = {d['t']:+.2f}",
              f"   spread {d['spread_bps']:.2f} bps, so net {d['net_bps']:+.4f} bps"
              + ("  SIGNIFICANTLY POSITIVE" if d["net_significant"] else ""),
              f"   this sample can only detect a drift above {d['detectable_bps']:.4f} bps; anything smaller is",
              f"   invisible here and would not pay the spread anyway.", ""]
    rg = r.get("regime")
    if rg:
        L += [f"2. REGIMES   {rg['windows']:,} independent windows, state from the trailing {rg['lookback']} ticks,",
              f"   return measured over the next {rg['horizon']}"]
        for s in sorted(rg["per_state"]):
            v = rg["per_state"][s]
            nm = {-1: "trailing down", 0: "trailing flat", 1: "trailing up"}[s]
            L.append(f"   {nm:<15} n={v['n']:>5}   forward {v['mean_bps']:+8.3f} bps  (se {v['se_bps']:.3f})")
        L += [f"   largest state drift {rg['max_abs_bps']:.3f} bps against a chance level of "
              f"{rg['null_95_bps']:.3f}, p = {rg['p']:.4f}",
              "   " + ("A state drift beyond chance: worth a second look."
                       if rg["p"] <= 0.01 else "Nothing beyond what shuffled state labels produce."), ""]
    sp = r.get("steps")
    if sp:
        L += [f"3. STEP SHAPE   up {sp['p_up'] * 100:.2f}%, down {sp['p_down'] * 100:.2f}%, "
              f"flat {sp['p_flat'] * 100:.2f}%",
              f"   average up move {sp['mean_up_bps']:+.3f} bps, average down {sp['mean_down_bps']:+.3f} bps",
              f"   probability-weighted: up {sp['expected_up_bps']:+.4f}, down {sp['expected_down_bps']:+.4f}, "
              f"net {sp['imbalance_bps']:+.4f} bps per tick",
              f"   {sp['distinct_step_sizes']} distinct step sizes"
              + (f" {sp['step_sizes']} - a genuine step process" if sp["is_stepwise"] else " - continuous, not stepwise"),
              "   " + ("The asymmetry nets to zero: a shape, not an edge."
                       if abs(sp["imbalance_bps"]) < 2 * sp["se_bps"]
                       else "The asymmetry does NOT net to zero: there is a drift here."), ""]
    for k, v in r.get("errors", {}).items():
        L.append(f"   {k}: skipped ({v})")
    L += ["", f"VERDICT: {r.get('verdict', 'incomplete')}"]
    if r.get("verdict", "").startswith("CLOSED"):
        L += ["  No drift distinguishable from zero, so this family is a fair game and every entry rule on it has",
              "  zero expectancy before costs. Close it and do not run indicator grids on it."]
    elif "BEATS" in r.get("verdict", "") or "SECOND LOOK" in r.get("verdict", ""):
        L += ["  Before believing this: re-run on a different stretch of ticks, confirm the spread figure is",
              "  real rather than assumed, and remember the lifetime trial counter. A first positive result on",
              "  one sample is a lead, not a finding."]
    return "\n".join(L)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("symbols", nargs="?", default=None, help="one Deriv symbol, or use --symbols")
    ap.add_argument("--symbols", dest="many", default=None, help="comma separated")
    ap.add_argument("--pages", type=int, default=40)
    ap.add_argument("--hold", type=int, default=5)
    ap.add_argument("--spread-bps", type=float, default=2.0)
    ap.add_argument("--lookback", type=int, default=120)
    ap.add_argument("--horizon", type=int, default=20)
    ap.add_argument("--sims", type=int, default=2000)
    ap.add_argument("--list", action="store_true", help="print the guessed candidate codes and stop")
    a = ap.parse_args(argv)
    if a.list:
        print("Guessed codes, which may be wrong. Get the real ones from the Active Symbols call:")
        print("  " + ", ".join(CANDIDATES))
        return
    syms = [s.strip() for s in (a.many or a.symbols or "").split(",") if s.strip()]
    if not syms:
        raise SystemExit("name at least one symbol, or --list to see the guesses")
    from analysis_checker import tick_scalp as ts
    from analysis_checker import trials
    for sym in syms:
        print(f"{sym}: loading {a.pages} pages of ticks ...", flush=True)
        try:
            p = ts.load_ticks(sym, a.pages)["p"]
        except Exception as e:
            print(f"  skipped: {str(e)[:110]}\n")
            continue
        r = audit(p, a.hold, a.spread_bps, a.lookback, a.horizon, a.sims)
        trials.record(f"structure audit {sym}", 3)
        print()
        print(format_audit(r, sym, a.spread_bps))
        print()
    print(trials.line())


if __name__ == "__main__":
    main()
