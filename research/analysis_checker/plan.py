#!/usr/bin/env python3
"""
Measure whole trade plans, not fixed-horizon returns.

A base rate over "10 bars forward" cannot say whether a plan works, because a plan is a
stop, a target and a time limit, and which of the three arrives first is the whole result.
Two plans on the same signal with the same expectancy can show a 25% win rate or a 75%
one purely from where the barriers sit.

So every setup here is run as the trade it would actually be:

  ENTRY     the open of the bar AFTER the signal, never the close that produced it,
            with half the spread paid on the way in and half on the way out
  STOP      a distance in units of that hour's typical range
  TARGET    one or two, same units
  TIME      close at the market if neither barrier is reached
  AMBIGUOUS when a single bar contains both the stop and the target, it counts as a
            stop. The bar does not say which came first and assuming the good one is
            how a backtest invents money.

REWARD TO RISK IS NOT AN EDGE
    On a driftless walk a 1:3 plan wins about 25% of the time and a 1:1 plan about 50%,
    and both lose exactly the spread. The breakeven win rate for reward R at cost c
    (in units of risk) is (1 + c) / (1 + R), and it is printed beside the measured rate
    on every run. A plan is only worth taking when the measured rate clears it, and
    clears the same plan run on random entries.

    python3 research/analysis_checker/plan.py --symbol BOOM500 --stop 1.0 --target 2.0
    python3 research/analysis_checker/plan.py --symbol frxXAUUSD --gran 900 --spread-bps 3
"""
import argparse
import os
import sys
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

STOP_FIRST = True          # an ambiguous bar resolves against the trade


# ─────────────────────────────────────────────────────────── volatility by hour

def true_range(high: np.ndarray, low: np.ndarray, close: np.ndarray) -> np.ndarray:
    prev = np.concatenate([[close[0]], close[:-1]])
    return np.maximum(high - low, np.maximum(np.abs(high - prev), np.abs(low - prev)))


def seasonal_atr(epoch: np.ndarray, high, low, close, lookback_days: int = 20) -> np.ndarray:
    """Typical range for each bar's own hour of day, from PAST days only.

    A 1.5x candle at 03:00 is a far rarer thing than the same candle at 13:30, so a single
    ATR over all hours mislabels both. Built causally: the value at bar i uses only hours
    that closed before it."""
    tr = true_range(np.asarray(high, float), np.asarray(low, float), np.asarray(close, float))
    hours = np.array([datetime.fromtimestamp(t, timezone.utc).hour for t in epoch])
    out = np.full(len(tr), np.nan)
    for h in range(24):
        idx = np.where(hours == h)[0]
        if len(idx) == 0:
            continue
        vals = tr[idx]
        run = np.full(len(idx), np.nan)
        for k in range(1, len(idx)):                       # strictly past bars of this hour
            lo = max(0, k - lookback_days)
            run[k] = np.nanmean(vals[lo:k])
        out[idx] = run
    # Causal fallback for the first bar of each hour: the mean of true ranges STRICTLY
    # before it. A global median would be computed partly from bars that had not happened.
    run_sum = np.cumsum(tr)
    idxs = np.arange(len(tr))
    past_mean = np.where(idxs > 0, (run_sum - tr) / np.maximum(idxs, 1), tr[0] if len(tr) else 1.0)
    fallback = np.where(past_mean > 0, past_mean, float(tr[0]) if len(tr) and tr[0] > 0 else 1.0)
    return np.where(np.isfinite(out) & (out > 0), out, fallback)


# ─────────────────────────────────────────────────────────── one plan

def run_plan(open_, high, low, close, i: int, side: int, stop_d: float, t1_d: float,
             t2_d: Optional[float], time_bars: int, spread: float) -> Optional[Dict]:
    """One trade, in R-multiples of the stop. `i` is the signal bar; entry is bar i+1's open."""
    e = i + 1
    if e >= len(open_) or stop_d <= 0:
        return None
    mid   = float(open_[e])                                  # OHLC are mid prices
    entry = mid + side * spread / 2.0                        # filled at the far side
    # Barriers are levels in the market, so they hang off the mid, not off the fill. Hanging
    # them off the fill makes the entry half of the spread cancel and charges only half.
    stop  = mid - side * stop_d
    t1    = mid + side * t1_d
    t2    = None if t2_d is None else mid + side * t2_d
    risk  = stop_d

    last = min(len(close) - 1, e + time_bars)
    for j in range(e, last + 1):
        hit_stop = (low[j] <= stop) if side > 0 else (high[j] >= stop)
        hit_t1   = (high[j] >= t1)  if side > 0 else (low[j] <= t1)
        hit_t2   = t2 is not None and ((high[j] >= t2) if side > 0 else (low[j] <= t2))

        if hit_stop and (hit_t1 or hit_t2) and STOP_FIRST:
            px, why = stop, "stop (ambiguous bar)"
        elif hit_stop:
            px, why = stop, "stop"
        elif hit_t2:
            px, why = t2, "target2"
        elif hit_t1:
            px, why = t1, "target1"
        else:
            continue
        exit_px = px - side * spread / 2.0                   # and half on the way out
        return {"R": side * (exit_px - entry) / risk, "bars": j - e, "why": why,
                "entry": entry, "exit": exit_px}

    exit_px = float(close[last]) - side * spread / 2.0
    return {"R": side * (exit_px - entry) / risk, "bars": last - e, "why": "time",
            "entry": entry, "exit": exit_px}


# ─────────────────────────────────────────────────────────── a set of plans

def breakeven_win_rate(R: float, cost_in_R: float) -> float:
    """p such that p*R - (1-p) - c = 0."""
    return (1.0 + cost_in_R) / (1.0 + R)


def summarise(trades: List[Dict], R_target: float, cost_in_R: float) -> Dict:
    """The numbers a trader reads, not just a mean."""
    if not trades:
        return {"n": 0, "enough": False}
    r = np.array([t["R"] for t in trades], float)
    wins, losses = r[r > 0], r[r <= 0]
    equity = np.cumsum(r)
    peak = np.maximum.accumulate(np.concatenate([[0.0], equity]))[1:]
    dd = float(np.max(peak - equity)) if len(equity) else 0.0

    streak = worst = 0
    for x in r:
        streak = streak + 1 if x <= 0 else 0
        worst = max(worst, streak)

    se = float(r.std(ddof=1) / np.sqrt(len(r))) if len(r) > 1 else float("nan")
    be = breakeven_win_rate(R_target, cost_in_R)
    return {
        "n": len(r), "enough": len(r) >= 20,
        "win": float((r > 0).mean()), "breakeven_win": be,
        "avg_R": float(r.mean()), "se_R": se, "detectable_R": 1.96 * se,
        "profit_factor": float(wins.sum() / abs(losses.sum())) if losses.sum() else float("inf"),
        "max_dd_R": dd, "worst_streak": worst,
        "median_bars": float(np.median([t["bars"] for t in trades])),
        "exits": {w: sum(1 for t in trades if t["why"].startswith(w))
                  for w in ("stop", "target1", "target2", "time")},
    }


def evaluate(bars: Dict, signals: Sequence[Tuple[int, int]], stop_mult: float, t1_mult: float,
             t2_mult: Optional[float], time_bars: int, spread_bps: float,
             atr: Optional[np.ndarray] = None) -> Dict:
    o, h, l, c = (np.asarray(bars[k], float) for k in ("open", "high", "low", "close"))
    if atr is None:
        atr = seasonal_atr(np.asarray(bars["epoch"], float), h, l, c)
    out = []
    for i, side in signals:
        if i + 1 >= len(o):
            continue
        a = float(atr[i])
        if not np.isfinite(a) or a <= 0:
            continue
        spread = float(o[i + 1]) * spread_bps / 1e4
        t = run_plan(o, h, l, c, i, side, stop_mult * a, t1_mult * a,
                     None if t2_mult is None else t2_mult * a, time_bars, spread)
        if t:
            out.append(t)
    cost_in_R = (spread_bps / 1e4 * float(np.median(c))) / (stop_mult * float(np.nanmedian(atr))) \
        if stop_mult > 0 else 0.0
    return {"trades": out, "summary": summarise(out, t1_mult / stop_mult, cost_in_R),
            "cost_in_R": cost_in_R, "R_target": t1_mult / stop_mult}


def coin_flip(bars: Dict, n: int, dirs: Sequence[int], stop_mult, t1_mult, t2_mult,
              time_bars, spread_bps, atr=None, seed: int = 11) -> Dict:
    """The same plan, entered at random. This is the comparison that matters: a plan can
    look good purely because of where its barriers sit."""
    rng = np.random.default_rng(seed)
    hi = len(bars["close"]) - time_bars - 3
    if hi <= 10:
        return {"trades": [], "summary": {"n": 0, "enough": False}}
    picks = [(int(rng.integers(5, hi)), int(dirs[int(rng.integers(len(dirs)))])) for _ in range(n)]
    return evaluate(bars, picks, stop_mult, t1_mult, t2_mult, time_bars, spread_bps, atr)


def format_report(name: str, real: Dict, null: Dict, spread_bps: float) -> str:
    s, ns = real["summary"], null["summary"]
    if not s.get("n"):
        return f"{name:<16} no trades"
    be = s["breakeven_win"] * 100
    L = [f"{name:<16} {s['n']:>5} trades   win {s['win']*100:>5.1f}%  (breakeven {be:.1f}%)   "
         f"avg {s['avg_R']:+.3f}R +/- {s['detectable_R']:.3f}"]
    L.append(f"{'':<16} profit factor {s['profit_factor']:.2f}   max drawdown {s['max_dd_R']:.1f}R   "
             f"worst streak {s['worst_streak']}   median {s['median_bars']:.0f} bars")
    ex = s["exits"]
    L.append(f"{'':<16} exits: stop {ex['stop']}, t1 {ex['target1']}, t2 {ex['target2']}, "
             f"time {ex['time']}")
    if ns.get("n"):
        diff = s["avg_R"] - ns["avg_R"]
        se = np.sqrt(s["se_R"] ** 2 + ns["se_R"] ** 2)
        # detectable_R above is the floor on the plan's own mean. The floor that decides
        # anything is the one on the DIFFERENCE against random, because the time stop
        # inflates both means identically and only their gap survives it.
        L.append(f"{'':<16} same plan, random entries: {ns['avg_R']:+.3f}R  "
                 f"(win {ns['win']*100:.1f}%)   difference {diff:+.3f}R, t {diff/se if se else 0:+.2f}")
        L.append(f"{'':<16} smallest difference this sample could see: {1.96*se:.3f}R"
                 + ("   <<< the measured difference is under it"
                    if abs(diff) < 1.96 * se else ""))
    return "\n".join(L)


def family_bar(cells: int) -> float:
    """One-sided Bonferroni z for keeping the best of `cells` tried combinations.

    A plan is rarely the first thing tried. Every symbol, granularity, stop and target
    swept is another cell, and keeping the best of many needs a higher bar than the first
    and only guess. 1 cell -> 1.65, 150 -> 3.40, 300 -> 3.59. Pass --cells honestly: the
    count is how many combinations were LOOKED at, not how many were kept.
    """
    if cells <= 1:
        return 1.645
    from statistics import NormalDist
    return NormalDist().inv_cdf(1.0 - 0.05 / float(cells))


def verdict(real: Dict, null: Dict, cells: int = 1) -> str:
    s, ns = real["summary"], null["summary"]
    if not s.get("enough"):
        return "TOO FEW TRADES — this is missing evidence, not a negative result."
    if s["avg_R"] <= 0:
        return "LOSES. The plan does not clear its own costs."
    if not ns.get("n"):
        return "POSITIVE but untested against random entries."
    se = np.sqrt(s["se_R"] ** 2 + ns["se_R"] ** 2)
    diff = s["avg_R"] - ns["avg_R"]
    t = diff / se if se else 0.0
    bar = family_bar(cells)
    tag = f"bar {bar:.2f} for {cells} cell" + ("s" if cells != 1 else "")
    # Three outcomes, monotone in t. "Worse than random" is a claim in its own right and
    # answers to the standard 95% magnitude bar; "beats random" is the one that would put
    # money at risk, so it answers to the family bar. A sign with no significance behind it
    # is neither - treating any negative difference as a finding is the same error as
    # treating any positive one as a finding.
    if t <= -1.96:
        return (f"WORSE THAN RANDOM entries on the same plan ({diff:+.3f}R, t {t:+.2f}). "
                f"The plan's positive mean is the time stop truncating losers, not an edge.")
    if t < bar:
        return (f"POSITIVE on its own but not distinguishable from the same plan entered at "
                f"random ({diff:+.3f}R, t {t:+.2f}, {tag}). The barriers are doing the work.")
    return (f"BEATS RANDOM ENTRIES on the same plan ({diff:+.3f}R, t {t:+.2f}, {tag}). "
            f"Re-run on another stretch and another symbol before risking anything.")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbol", default="BOOM500")
    ap.add_argument("--gran", type=int, default=60)
    ap.add_argument("--pages", type=int, default=20)
    ap.add_argument("--stop", type=float, default=1.0, help="stop in seasonal ATRs")
    ap.add_argument("--target", type=float, default=2.0, help="first target in seasonal ATRs")
    ap.add_argument("--target2", type=float, default=None)
    ap.add_argument("--time-bars", type=int, default=24)
    ap.add_argument("--spread-bps", type=float, default=2.0)
    ap.add_argument("--cells", type=int, default=1,
                    help="how many symbol/granularity/stop/target combinations were looked "
                         "at before this one; raises the significance bar accordingly")
    ap.add_argument("--csv")
    a = ap.parse_args(argv)
    from analysis_checker import candles, ict, trials, walk_forward as wf

    d = candles.load_ohlc_csv(a.csv) if a.csv else wf.load_bars(a.symbol, a.gran, a.pages)
    o, h, l, c = (np.asarray(d[k], float) for k in ("open", "high", "low", "close"))
    atr = seasonal_atr(np.asarray(d["epoch"], float), h, l, c)

    events = ict.structure_events(h, l, c)
    gaps   = ict.fair_value_gaps(h, l)
    obs    = ict.order_blocks(o, h, l, c, events)
    sets: Dict[str, List[Tuple[int, int]]] = {"BOS": [], "CHoCH": [], "FVG": [], "order block": []}
    for e in events: sets[e["kind"]].append((e["bar"], e["dir"]))
    for g in gaps:   sets["FVG"].append((g["bar"], g["dir"]))
    for b in obs:    sets["order block"].append((b["known_at"], b["dir"]))

    print()
    print(f"PLAN SIMULATOR   {a.symbol}   {len(c)} bars   stop {a.stop} ATR, target {a.target} ATR"
          + (f", second target {a.target2} ATR" if a.target2 else "")
          + f", time stop {a.time_bars} bars, spread {a.spread_bps} bps")
    print(f"reward to risk {a.target / a.stop:.2f} : 1")
    if a.stop < 2.0:
        print(f"NOTE: a {a.stop:.1f} ATR stop sits about one bar's range away, so the walk overshoots")
        print("      it by as much as the stop itself. Win rates come out well above the textbook")
        print("      figure and the printed breakeven understates what the plan needs. 2 ATR or more")
        print("      behaves the way the arithmetic assumes.")
    print()
    for name, sig in sets.items():
        if not sig:
            continue
        real = evaluate(d, sig, a.stop, a.target, a.target2, a.time_bars, a.spread_bps, atr)
        null = coin_flip(d, max(2000, len(sig)), [s for _, s in sig], a.stop, a.target,
                         a.target2, a.time_bars, a.spread_bps, atr)
        print(format_report(name, real, null, a.spread_bps))
        print(f"{'':<16} {verdict(real, null, a.cells)}")
        print()
        trials.record(f"plan {a.symbol} {name}", 1)
    print(trials.line())


if __name__ == "__main__":
    main()
