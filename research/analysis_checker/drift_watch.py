#!/usr/bin/env python3
"""
Has Deriv changed the generator under you?

Every number in the risk system is measured from past ticks: the spike rate, the spike size, the volatility.
If Deriv retunes a synthetic index, those numbers go stale silently and the position size you computed is
wrong. This compares a recent window against an earlier baseline and tests three published parameters:

  SPIKE RATE    Boom 500 should spike about once every 500 ticks. Tested as a rate comparison between the two
                windows, conditional on the total number of spikes, which is the exact test for Poisson rates.
  VOLATILITY    The ordinary tick-to-tick movement between spikes. Tested by permuting the two windows'
                returns and comparing variance ratios.
  SPIKE SIZE    The distribution of the spikes themselves. Same permutation idea, on the mean exceedance.

All three are permutation tests, so nothing is assumed about the shape of the distributions, and no library
beyond numpy is needed.

    python3 research/analysis_checker/drift_watch.py BOOM500 --pages 80
    python3 research/analysis_checker/drift_watch.py JD75 --split 0.5 --sims 4000

This finds a CHANGE IN THE GENERATOR. It is not a signal and it does not predict anything: a changed spike
rate tells you to re-measure your tail bound, not to take a trade.
"""
import argparse
import os
import sys
from typing import Dict, List, Optional, Sequence

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SPIKE_MULT = 8.0        # a move this many times the median absolute move counts as a spike


def tick_returns(prices: Sequence[float]) -> np.ndarray:
    p = np.asarray(prices, float)
    return np.diff(p) / p[:-1]


def spike_threshold(r: np.ndarray, mult: float = SPIKE_MULT) -> float:
    """A move this large counts as a spike. Taken from the median absolute move, which the spikes themselves
    barely shift because they are rare."""
    return mult * max(float(np.median(np.abs(r))), 1e-12)


def spike_mask(r: np.ndarray, mult: float = SPIKE_MULT, thresh: Optional[float] = None) -> np.ndarray:
    """Marks moves far larger than typical.

    Pass `thresh` to use one fixed yardstick across windows. Recomputing it per window is wrong for drift
    testing: if ordinary volatility changes, the threshold moves with it, more or fewer ordinary moves get
    counted as spikes, and a genuine change in the spike RATE is hidden by the change in volatility."""
    t = spike_threshold(r, mult) if thresh is None else thresh
    return np.abs(r) > t


def spikes_needed(factor: float = 2.0, alpha: float = 0.01) -> int:
    """Spikes needed in the BASELINE window to detect the rate changing by `factor`, with about 80% power.

    From the conditional binomial test: with rates r and r/f over equal windows the split deviates from even
    by (f-1)/(2(f+1)) of the total, and the standard deviation is half the root of the total, so the required
    baseline count falls out directly. For Boom 500 at 2 seconds a tick, 65 spikes is about 18 hours of ticks
    per window. Below that the test is not wrong, it is just blind, which is why the report prints it."""
    if factor <= 1.0:
        return 0
    z = {0.05: 1.96, 0.01: 2.576, 0.001: 3.29}.get(round(alpha, 4), 2.576) + 0.84      # critical + 80% power
    shift = (factor - 1.0) / (2.0 * (factor + 1.0))
    tot = (z / (2.0 * shift)) ** 2
    return int(np.ceil(tot * factor / (1.0 + factor)))


def rate_test(n1: int, m1: int, n2: int, m2: int, sims: int = 20000, seed: int = 31) -> Dict:
    """Are n1 events in m1 ticks and n2 in m2 the same underlying rate? Conditional on n1+n2, the split is
    binomial with p = m1/(m1+m2) under the null, so simulate that directly."""
    tot = n1 + n2
    p = m1 / float(m1 + m2)
    out = {"rate1": n1 / m1 if m1 else float("nan"), "rate2": n2 / m2 if m2 else float("nan"),
           "n1": n1, "n2": n2, "m1": m1, "m2": m2}
    if tot == 0:
        out.update({"p": float("nan"), "note": "no events in either window"})
        return out
    rng = np.random.default_rng(seed)
    draws = rng.binomial(tot, p, sims)
    obs = abs(n1 - tot * p)
    out["p"] = float((np.abs(draws - tot * p) >= obs - 1e-9).mean())
    out["every1"] = 1.0 / out["rate1"] if out["rate1"] > 0 else float("inf")
    out["every2"] = 1.0 / out["rate2"] if out["rate2"] > 0 else float("inf")
    return out


def permutation_test(a: Sequence[float], b: Sequence[float], stat: str = "var", sims: int = 4000,
                     seed: int = 37) -> Dict:
    """Two-sample permutation test on the variance ratio or the mean ratio."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    a, b = a[np.isfinite(a)], b[np.isfinite(b)]
    if len(a) < 30 or len(b) < 30:
        return {"p": float("nan"), "note": f"too few points ({len(a)}, {len(b)})", "n1": len(a), "n2": len(b)}
    f = (lambda x: float(np.var(x))) if stat == "var" else (lambda x: float(np.mean(np.abs(x))))
    s1, s2 = f(a), f(b)
    obs = abs(np.log(max(s2, 1e-300) / max(s1, 1e-300)))
    pool = np.concatenate([a, b])
    n1 = len(a)
    rng = np.random.default_rng(seed)
    cnt = 0
    for _ in range(sims):
        rng.shuffle(pool)
        d = abs(np.log(max(f(pool[n1:]), 1e-300) / max(f(pool[:n1]), 1e-300)))
        cnt += d >= obs - 1e-12
    return {"p": float((cnt + 1) / (sims + 1)), "stat1": s1, "stat2": s2,
            "ratio": float(s2 / s1) if s1 > 0 else float("inf"), "n1": n1, "n2": len(b)}


def check(prices: Sequence[float], split: float = 0.5, mult: float = SPIKE_MULT, sims: int = 4000) -> Dict:
    """Splits the tick history into an earlier baseline and a recent window and tests all three parameters."""
    r = tick_returns(prices)
    if len(r) < 4000:
        raise ValueError(f"need at least 4000 ticks, have {len(r)}")
    cut = int(len(r) * split)
    r1, r2 = r[:cut], r[cut:]
    thresh = spike_threshold(r, mult)                  # one yardstick for both windows, see spike_mask
    sp1, sp2 = spike_mask(r1, mult, thresh), spike_mask(r2, mult, thresh)
    return {"ticks": len(r), "cut": cut, "mult": mult, "spike_threshold_bps": thresh * 1e4,
            "spikes_needed_2x": spikes_needed(2.0), "baseline_spikes": int(sp1.sum()),
            "spike_rate": rate_test(int(sp1.sum()), len(r1), int(sp2.sum()), len(r2), sims * 5),
            "volatility": permutation_test(r1[~sp1], r2[~sp2], "var", sims),
            "spike_size": permutation_test(r1[sp1], r2[sp2], "mean", sims)}


def format_check(res: Dict, symbol: str = "", alpha: float = 0.01) -> str:
    def verdict(p):
        if not np.isfinite(p):
            return "not testable"
        return "CHANGED" if p <= alpha else ("possibly changed" if p <= 0.05 else "stable")
    L = [f"DRIFT WATCH{('  ' + symbol) if symbol else ''}",
         f"{res['ticks']:,} ticks, split into {res['cut']:,} baseline and {res['ticks'] - res['cut']:,} recent. "
         f"A spike is a move over {res['spike_threshold_bps']:.1f} bps ({res['mult']:g}x the median of the whole "
         f"history, one yardstick for both windows).", "",
         "parameter     baseline        recent          change   p      verdict"]
    s = res["spike_rate"]
    if np.isfinite(s.get("p", float("nan"))):
        L.append(f"{'spike rate':<13} 1 in {s['every1']:<10.0f} 1 in {s['every2']:<10.0f} "
                 f"{s['rate2'] / s['rate1'] if s['rate1'] else float('nan'):>6.2f}x  {s['p']:.3f}  {verdict(s['p'])}")
    else:
        L.append(f"{'spike rate':<13} {s.get('note', 'not testable')}")
    for key, label, unit in (("volatility", "volatility", "bps/tick"), ("spike_size", "spike size", "bps")):
        d = res[key]
        if not np.isfinite(d.get("p", float("nan"))):
            L.append(f"{label:<13} {d.get('note', 'not testable')}")
            continue
        a = np.sqrt(d["stat1"]) * 1e4 if key == "volatility" else d["stat1"] * 1e4
        b = np.sqrt(d["stat2"]) * 1e4 if key == "volatility" else d["stat2"] * 1e4
        L.append(f"{label:<13} {a:<15.2f} {b:<15.2f} {b / a if a else float('nan'):>6.2f}x  {d['p']:.3f}  {verdict(d['p'])}")
    need, have = res.get("spikes_needed_2x", 0), res.get("baseline_spikes", 0)
    if need and have < need:
        L += ["", f"UNDERPOWERED: {have} spikes in the baseline window. Detecting even a halving of the spike rate",
              f"  needs about {need}. A 'stable' verdict on the spike rate here means 'not measured', not 'unchanged'.",
              f"  Fetch roughly {int(np.ceil(need / max(have, 1)))}x more tick history and re-run."]
    changed = [k for k in ("spike_rate", "volatility", "spike_size")
               if np.isfinite(res[k].get("p", float("nan"))) and res[k]["p"] <= alpha]
    L.append("")
    if changed:
        L += [f"ACTION: {', '.join(x.replace('_', ' ') for x in changed)} changed at the {alpha:.0%} level.",
              "Re-run tail_bound.py on fresh ticks and resize before trading this symbol again.",
              "Any number measured before the change is stale, including the spike gap in the risk governor."]
    else:
        L += ["No parameter changed. The measured spike gap and tail bound are still current.",
              "Three tests at this level means roughly a 3% chance of one false alarm per run, so one",
              "'possibly changed' on its own is not evidence. Re-run before acting on it."]
    L += ["", "This detects a change in the generator. It is not a trading signal: a different spike rate tells you",
          "to re-measure your risk, not to take a position."]
    return "\n".join(L)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("symbol", help="Deriv symbol, e.g. BOOM500, or a path to a tick CSV")
    ap.add_argument("--pages", type=int, default=60)
    ap.add_argument("--split", type=float, default=0.5, help="share of the history used as the baseline")
    ap.add_argument("--mult", type=float, default=SPIKE_MULT)
    ap.add_argument("--sims", type=int, default=4000)
    ap.add_argument("--alpha", type=float, default=0.01)
    a = ap.parse_args(argv)
    if os.path.exists(a.symbol):
        arr = np.loadtxt(a.symbol, delimiter=",", skiprows=1)
        p = arr[:, 1] if arr.ndim > 1 else arr
    else:
        from analysis_checker import tick_scalp as ts
        print(f"loading {a.pages} pages of {a.symbol} ticks ...", flush=True)
        p = ts.load_ticks(a.symbol, a.pages)["p"]
    print()
    print(format_check(check(p, a.split, a.mult, a.sims), a.symbol, a.alpha))


if __name__ == "__main__":
    main()
