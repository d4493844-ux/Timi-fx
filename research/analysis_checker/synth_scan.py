#!/usr/bin/env python3
"""
Scan Deriv synthetic indices with the tick scalp tester, and test Boom/Crash spike timing.

  python3 research/analysis_checker/synth_scan.py scan                      # every synthetic index
  python3 research/analysis_checker/synth_scan.py scan --symbols BOOM500,CRASH500 --pages 100
  python3 research/analysis_checker/synth_scan.py scan --stop-bps 5          # same, with a hard stop (fills past it on a spike)
  python3 research/analysis_checker/synth_scan.py spikes BOOM500 --pages 150 # is the next spike predictable from time since the last one?

scan prints one line per symbol: gross edge (the best variant minus random entries, before cost), how many variants
clear at the assumed cost, and for Boom/Crash the fixed-direction payoff shape. spikes tests whether the chance of a
spike changes with the number of ticks since the previous one (a memoryless generator says it does not) and whether
trading only at certain ages helps.
"""
import argparse
import os
import sys
from typing import Dict, List

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import deriv_history, signal_bridge, tick_scalp as ts, trials  # noqa: E402

SYMBOLS = ["R_10", "R_25", "R_50", "R_75", "R_100",
           "1HZ10V", "1HZ25V", "1HZ50V", "1HZ75V", "1HZ100V",
           "BOOM300N", "BOOM500", "BOOM1000", "CRASH300N", "CRASH500", "CRASH1000",
           "JD10", "JD25", "JD50", "JD75", "JD100", "stpRNG"]
DEFAULT_COST_BPS = 2.0
AGE_EDGES = [1, 25, 75, 150, 300, 500, 800, 1300, 10 ** 9]


# ---------------------------------------------------------------- scan

def scan_symbol(sym: str, pages: int, cost_bps: float, stop_bps, loader=None) -> Dict:
    loader = loader or ts.load_ticks
    d = loader(sym, pages)
    stop = stop_bps / 1e4 if stop_bps else None
    free = ts.run_grid(d, 0.0, stop, record=False)    # same variants as the paid run: count them once
    paid = ts.run_grid(d, cost_bps / 1e4, stop)
    signal = [r for r in free if r["mode"] in ("follow", "fade") and r["n"] >= ts.MIN_TRADES]
    best = max(signal, key=lambda r: r["exp_bps"] - r["rand_bps"]) if signal else None
    out = {"symbol": sym, "ticks": len(d["t"]), "hours": (d["t"][-1] - d["t"][0]) / 3600,
           "gap": float(np.median(np.diff(d["t"]))), "cleared": sum(r["verdict"] == "CLEARED" for r in paid),
           "variants": len(paid), "best": best, "fixed": {}}
    if best:
        out["gross_edge"] = best["exp_bps"] - best["rand_bps"]
    for r in free:
        if r["mode"] in ("short", "long") and r["hold"] == ts.HOLDS[-1] and r["delay"] == 0 and r.get("profile"):
            out["fixed"][r["mode"]] = {**r["profile"], "net": r["exp_bps"]}
    return out


def row_line(r: Dict) -> str:
    if "error" in r:
        return f"{r['symbol']:<10} ERROR {r['error']}"
    b = r["best"]
    edge = f"{r['gross_edge']:+.3f}" if b else "n/a"
    var = f"{b['hold']:.0f}s d{b['delay']:.0f}s {b['mode']} g{b['gate']:.1f} p={b['p']:.3f}" if b else "-"
    shapes = []
    for m in ("short", "long"):
        f = r["fixed"].get(m)
        if f:
            shapes.append(f"{m}: win {f['win'] * 100:.0f}% avg {f['avg_win_bps']:+.2f}/{f['avg_loss_bps']:+.2f} worst {f['worst_bps']:+.1f}")
    return (f"{r['symbol']:<10} {r['ticks']:>6} {r['hours']:5.1f} {r['gap']:3.1f}  {edge:>10}       {var:<27}"
            f"{r['cleared']:>2}/{r['variants']}   " + " | ".join(shapes))


def format_scan(rows: List[Dict], cost_bps: float, stop_bps) -> str:
    lines = [f"SYNTHETIC SCAN  cost assumed {cost_bps:.1f} bps" + (f", hard stop {stop_bps:.0f} bps" if stop_bps else ", no stop"),
             "", "symbol     ticks  hours gap  gross edge(bps)  best variant               cleared  fixed-direction shape (5s hold, no cost)"]
    lines += [row_line(r) for r in rows]
    lines += ["", "gross edge = best follow/fade variant minus random entries, before cost. A tradable edge needs it to be larger than the",
              "cost per trade AND the variant to clear. The assumed cost is a guess for synthetics, not a measured Deriv spread.",
              "", trials.line()]
    return "\n".join(lines)


# ---------------------------------------------------------------- spike timing

def detect_spikes(p: np.ndarray, direction: int = 0, k: float = 8.0) -> np.ndarray:
    """Tick indices of spikes: moves far larger than the typical tick move (robust scale), in `direction` if given."""
    r = np.diff(p) / p[:-1]
    scale = 1.4826 * np.median(np.abs(r - np.median(r)))
    scale = scale if scale > 0 else float(np.std(r)) or 1e-12
    big = (r * direction > k * scale) if direction else (np.abs(r) > k * scale)
    return np.nonzero(big)[0] + 1


def ages_from_spikes(n: int, spikes: np.ndarray) -> np.ndarray:
    """For each tick, ticks since the last spike (large before the first spike)."""
    age = np.full(n, 10 ** 6, dtype=np.int64)
    last = None
    s = set(spikes.tolist())
    for i in range(n):
        if i in s:
            last = i
            age[i] = 0
        elif last is not None:
            age[i] = i - last
    return age


def hazard_table(gaps: np.ndarray, tail: int, edges=AGE_EDGES):
    """Spikes and ticks-at-risk per age bin. gaps are completed inter-spike gaps; tail is the unfinished last gap."""
    obs, expo = np.zeros(len(edges) - 1), np.zeros(len(edges) - 1)
    for b, (lo, hi) in enumerate(zip(edges[:-1], edges[1:])):
        expo[b] = np.sum(np.clip(np.minimum(gaps, hi - 1) - lo + 1, 0, None)) + max(0, min(tail, hi - 1) - lo + 1)
        obs[b] = np.sum((gaps >= lo) & (gaps < hi))
    return obs, expo


def chi2_stat(obs: np.ndarray, expo: np.ndarray) -> float:
    rate = obs.sum() / max(expo.sum(), 1)
    exp = expo * rate
    ok = exp > 0
    return float(np.sum((obs[ok] - exp[ok]) ** 2 / exp[ok]))


def spike_timing(p: np.ndarray, direction: int, hold: int = 5, cost_frac: float = 0.0, sims: int = 1000, seed: int = 5) -> Dict:
    n = len(p)
    sp = detect_spikes(p, direction)
    out = {"n": n, "spikes": len(sp)}
    if len(sp) < 20:
        out["note"] = "too few spikes to test"
        return out
    gaps = np.diff(np.concatenate([[0], sp]))
    tail = n - 1 - sp[-1]
    obs, expo = hazard_table(gaps, tail)
    stat = chi2_stat(obs, expo)
    rate = len(sp) / n
    rng = np.random.default_rng(seed)
    cnt = 0
    for _ in range(sims):             # null: memoryless spikes at the same overall rate
        g = rng.geometric(rate, size=int(len(sp) * 1.5) + 20)
        cs = np.cumsum(g)
        cs = cs[cs < n]
        gg = np.diff(np.concatenate([[0], cs]))
        o2, e2 = hazard_table(gg, n - 1 - (cs[-1] if len(cs) else 0))
        cnt += chi2_stat(o2, e2) >= stat
    out.update({"rate": rate, "mean_gap": float(gaps.mean()), "hazard": [(lo, hi, float(o), float(e), (o / e if e > 0 else 0.0))
                for lo, hi, o, e in zip(AGE_EDGES[:-1], AGE_EDGES[1:], obs, expo)],
                "chi2": stat, "p_hazard": float((cnt + 1) / (sims + 1))})
    # does trading the drift direction only at certain ages help? gross return of a fixed-direction trade by age
    side = -direction if direction else 0
    if side:
        age = ages_from_spikes(n, sp)
        starts = np.arange(0, n - hold - 1, hold)
        ret = side * (p[starts + hold] - p[starts]) / p[starts] - cost_frac
        a = age[starts]
        rules = []
        for kk in (50, 150, 300, 500):
            late, early = ret[a >= kk], ret[a < kk]
            if len(late) < 100 or len(early) < 100:
                continue
            diff = late.mean() - early.mean()
            perm = []
            for _ in range(2000):
                m = rng.permutation(a >= kk)
                perm.append(ret[m].mean() - ret[~m].mean())
            pv = float((np.sum(np.abs(perm) >= abs(diff)) + 1) / 2001)
            rules.append({"age": kk, "late_bps": float(late.mean() * 1e4), "early_bps": float(early.mean() * 1e4),
                          "worst_late_bps": float(late.min() * 1e4), "p": pv})
        out["rules"] = rules
    return out


def format_spikes(sym: str, direction: int, res: Dict, cost_bps: float) -> str:
    lines = [f"SPIKE TIMING  {sym}", f"{res['n']} ticks, {res['spikes']} spikes detected"
             + (f", one per {res['mean_gap']:.0f} ticks on average" if "mean_gap" in res else "")]
    if "note" in res:
        return "\n".join(lines + [res["note"]])
    lines += ["", "ticks since last spike   spikes  ticks at risk  chance per tick"]
    for lo, hi, o, e, h in res["hazard"]:
        hi_s = "+" if hi > 10 ** 8 else f"-{hi - 1}"
        lines.append(f"  {lo:>5}{hi_s:<6}              {o:>6.0f}  {e:>12.0f}  {h:.5f}")
    verdict = "predictable timing" if res["p_hazard"] <= 0.01 else "no evidence the timing is predictable"
    lines += ["", f"constant-chance test p = {res['p_hazard']:.3f}  ({verdict})"]
    if res.get("rules"):
        lines += ["", f"Fixed-direction trade (against the spikes), 5s hold, no cost, by age since the last spike:",
                  "  rule              avg bps late   avg bps early   worst late   p"]
        for r in res["rules"]:
            lines.append(f"  age >= {r['age']:<4} ticks   {r['late_bps']:>10.3f}   {r['early_bps']:>12.3f}   {r['worst_late_bps']:>9.1f}   {r['p']:.3f}")
        lines.append("Four rules are tested, so one p below 0.05 turns up by luck about 1 time in 5. A rule only means something if p is below 0.01 AND late beats early by more than the cost per trade.")
    lines += ["", "Spikes are moves larger than 8 times the typical tick move. This tests the past on this tick history only."]
    return "\n".join(lines)


def direction_for(sym: str) -> int:
    u = sym.upper()
    return 1 if u.startswith("BOOM") else -1 if u.startswith("CRASH") else 0


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("scan")
    a.add_argument("--symbols", default=",".join(SYMBOLS))
    a.add_argument("--pages", type=int, default=100)
    a.add_argument("--cost-bps", type=float, default=DEFAULT_COST_BPS)
    a.add_argument("--stop-bps", type=float, default=None)
    b = sub.add_parser("spikes")
    b.add_argument("symbol")
    b.add_argument("--pages", type=int, default=150)
    b.add_argument("--cost-bps", type=float, default=0.0)
    args = ap.parse_args(argv)
    deriv_history.PROGRESS = lambda n, pg: print(f"    page {pg}, {n} ticks", flush=True)
    if args.cmd == "scan":
        rows = []
        for sym in [s.strip() for s in args.symbols.split(",") if s.strip()]:
            print(f"  {sym} ...", flush=True)
            try:
                r = scan_symbol(sym, args.pages, args.cost_bps, args.stop_bps)
            except Exception as e:      # keep going: one bad symbol code must not lose the rest
                r = {"symbol": sym, "error": str(e)[:100]}
            rows.append(r)
            print(row_line(r), flush=True)
        print()
        print(format_scan(rows, args.cost_bps, args.stop_bps))
    else:
        sym = signal_bridge.to_deriv(args.symbol)
        d = ts.load_ticks(sym, args.pages)
        direction = direction_for(sym)
        res = spike_timing(d["p"], direction, cost_frac=args.cost_bps / 1e4)
        print(format_spikes(sym, direction, res, args.cost_bps))


if __name__ == "__main__":
    main()
