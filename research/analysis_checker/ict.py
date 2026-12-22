#!/usr/bin/env python3
"""
ICT market-structure read, with what each setup has actually been worth.

This gives the analysis a discretionary trader would write by hand - market structure, fair value gaps,
order blocks, liquidity pools, premium and discount, killzone - for the bar you are standing on right now.
Then it does the thing a hand-written analysis cannot: for every setup it names, it reports how that exact
setup has performed on this symbol's own history, net of spread, against random entries.

WHY BOTH HALVES MATTER
    The labels on their own are a vocabulary, not evidence. "Bullish order block in discount during the
    London killzone" describes the chart; it does not say what happened next the last 300 times it
    appeared. Nothing tested in this project has beaten its spread, so the base rates here will probably
    be unflattering. That is the point of printing them beside the read rather than instead of it: you get
    the analysis you asked for AND the number that says how much to lean on it.

EVERY LABEL IS LOOKAHEAD-FREE
    A swing high at bar i is not knowable until k bars later, so a swing is only used from bar i+k onward.
    That lag is real and it is applied everywhere, including in the base rates. Without it the historical
    hit rates would be fiction, which is how most backtests of this material get their numbers.

    python3 research/analysis_checker/ict.py --symbol BOOM500
    python3 research/analysis_checker/ict.py --symbol frxXAUUSD --gran 900 --horizon 20
    python3 research/analysis_checker/ict.py --symbol R_100 --no-rates        # the read alone, faster
"""
import argparse
import os
import sys
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SWING_K = 2                 # bars either side that must be lower/higher for a swing
EQ_TOL = 0.15               # "equal" highs within this fraction of the recent range
OTE_LO, OTE_HI = 0.62, 0.79
KILLZONES = {"asian": (0, 3), "london": (7, 10), "newyork": (12, 15)}


# ---------------------------------------------------------------- structure

def swings(high: np.ndarray, low: np.ndarray, k: int = SWING_K) -> Tuple[np.ndarray, np.ndarray]:
    """Swing highs and lows as boolean masks.

    A swing high at i needs k lower highs on BOTH sides, so it cannot be known until bar i+k. The masks
    mark bar i; `confirmed_at` below converts that into the bar you could first have acted on."""
    n = len(high)
    sh = np.zeros(n, bool)
    sl = np.zeros(n, bool)
    for i in range(k, n - k):
        w_h, w_l = high[i - k:i + k + 1], low[i - k:i + k + 1]
        if high[i] == w_h.max() and (w_h.argmax() == k):
            sh[i] = True
        if low[i] == w_l.min() and (w_l.argmin() == k):
            sl[i] = True
    return sh, sl


def confirmed_at(idx: int, k: int = SWING_K) -> int:
    """The first bar at which a swing on bar `idx` is knowable."""
    return idx + k


def structure_events(high, low, close, k: int = SWING_K) -> List[Dict]:
    """Break of structure and change of character, using only confirmed swings.

    BOS: price closes beyond the most recent confirmed swing in the direction of the existing trend.
    CHoCH: it closes beyond the most recent confirmed swing AGAINST the trend, which is the first sign the
    trend has turned."""
    sh, sl = swings(high, low, k)
    hi_idx = [i for i in range(len(high)) if sh[i]]
    lo_idx = [i for i in range(len(low)) if sl[i]]
    events, trend = [], 0
    for b in range(k, len(close)):
        last_h = max([i for i in hi_idx if confirmed_at(i, k) <= b], default=None)
        last_l = max([i for i in lo_idx if confirmed_at(i, k) <= b], default=None)
        if last_h is not None and close[b] > high[last_h]:
            kind = "BOS" if trend >= 0 else "CHoCH"
            events.append({"bar": b, "kind": kind, "dir": 1, "level": float(high[last_h]),
                           "from_bar": last_h})
            trend = 1
            hi_idx = [i for i in hi_idx if i > last_h]
        elif last_l is not None and close[b] < low[last_l]:
            kind = "BOS" if trend <= 0 else "CHoCH"
            events.append({"bar": b, "kind": kind, "dir": -1, "level": float(low[last_l]),
                           "from_bar": last_l})
            trend = -1
            lo_idx = [i for i in lo_idx if i > last_l]
    return events


# ---------------------------------------------------------------- imbalances and blocks

def fair_value_gaps(high: np.ndarray, low: np.ndarray) -> List[Dict]:
    """Three-bar imbalance. Bullish when bar i-2's high is below bar i's low: the middle bar left a gap
    no trade filled. Known at bar i, so it is usable from bar i onward."""
    out = []
    for i in range(2, len(high)):
        if high[i - 2] < low[i]:
            out.append({"bar": i, "dir": 1, "bottom": float(high[i - 2]), "top": float(low[i])})
        elif low[i - 2] > high[i]:
            out.append({"bar": i, "dir": -1, "bottom": float(high[i]), "top": float(low[i - 2])})
    return out


def gap_filled(gaps: List[Dict], high: np.ndarray, low: np.ndarray, upto: int) -> List[Dict]:
    """Which gaps are still open at bar `upto`, looking only at bars after the gap and up to `upto`."""
    live = []
    for g in gaps:
        if g["bar"] >= upto:
            continue
        seg_lo = low[g["bar"] + 1:upto + 1]
        seg_hi = high[g["bar"] + 1:upto + 1]
        if len(seg_lo) == 0:
            live.append(g)
            continue
        touched = (seg_lo.min() <= g["bottom"]) if g["dir"] == 1 else (seg_hi.max() >= g["top"])
        if not touched:
            live.append(g)
    return live


def order_blocks(open_, high, low, close, events: List[Dict], lookback: int = 12) -> List[Dict]:
    """The last opposing candle before the move that broke structure.

    Found by walking back from the break, so it is known at the break bar and not before."""
    out = []
    for e in events:
        b = e["bar"]
        lo = max(0, b - lookback)
        if e["dir"] == 1:
            cand = [i for i in range(b, lo - 1, -1) if close[i] < open_[i]]
        else:
            cand = [i for i in range(b, lo - 1, -1) if close[i] > open_[i]]
        if cand:
            i = cand[0]
            out.append({"bar": i, "known_at": b, "dir": e["dir"], "kind": e["kind"],
                        "top": float(high[i]), "bottom": float(low[i])})
    return out


def liquidity_pools(high, low, k: int = SWING_K, tol: float = EQ_TOL) -> List[Dict]:
    """Equal highs and equal lows: where stops sit. Two confirmed swings within `tol` of the range."""
    sh, sl = swings(high, low, k)
    rng = float(np.nanmax(high) - np.nanmin(low)) or 1.0
    out = []
    for mask, arr, side in ((sh, high, "buyside"), (sl, low, "sellside")):
        idx = [i for i in range(len(arr)) if mask[i]]
        for a, b in zip(idx, idx[1:]):
            if abs(arr[a] - arr[b]) <= tol * rng * 0.1:
                out.append({"bars": (a, b), "known_at": confirmed_at(b, k), "side": side,
                            "level": float((arr[a] + arr[b]) / 2)})
    return out


def dealing_range(high, low, upto: int, window: int = 60) -> Dict:
    """Where price sits in its recent range. Below the midpoint is discount, above is premium."""
    lo_i = max(0, upto - window + 1)
    hi, lo = float(high[lo_i:upto + 1].max()), float(low[lo_i:upto + 1].min())
    span = hi - lo
    if span <= 0:
        return {"high": hi, "low": lo, "pos": 0.5, "zone": "flat", "ote": (lo, hi)}
    pos = (float(low[upto]) + float(high[upto])) / 2
    frac = (pos - lo) / span
    zone = "discount" if frac < 0.5 else "premium"
    return {"high": hi, "low": lo, "pos": frac, "zone": zone,
            "ote": (lo + (1 - OTE_HI) * span, lo + (1 - OTE_LO) * span) if zone == "discount"
            else (lo + OTE_LO * span, lo + OTE_HI * span)}


def killzone(epoch: float) -> str:
    h = datetime.fromtimestamp(epoch, timezone.utc).hour
    for name, (a, b) in KILLZONES.items():
        if a <= h < b:
            return name
    return "outside"


# ---------------------------------------------------------------- what it has been worth

def forward_return(close: np.ndarray, i: int, horizon: int, direction: int) -> Optional[float]:
    """Signal at the close of bar i, enter at the close of bar i (the next price available), exit after
    `horizon` bars. In bps, signed by the direction the setup called."""
    j = i + horizon
    if j >= len(close) or i < 0:
        return None
    return float(direction * (close[j] / close[i] - 1.0) * 1e4)


def base_rate(close: np.ndarray, signals: List[Tuple[int, int]], horizon: int, cost_bps: float,
              seed: int = 9) -> Dict:
    """How this setup has actually done, against random entries of the same count and direction mix."""
    rs = [forward_return(close, b, horizon, d) for b, d in signals]
    rs = np.array([x for x in rs if x is not None])
    if len(rs) < 20:
        return {"n": len(rs), "enough": False}
    net = rs - cost_bps
    rng = np.random.default_rng(seed)
    dirs = [d for _, d in signals]
    pool = []
    for _ in range(4000):
        i = int(rng.integers(horizon, len(close) - horizon - 1))
        d = dirs[int(rng.integers(len(dirs)))]
        v = forward_return(close, i, horizon, d)
        if v is not None:
            pool.append(v - cost_bps)
    pool = np.array(pool)
    se = float(net.std(ddof=1) / np.sqrt(len(net)))
    return {"n": len(net), "enough": True, "mean_bps": float(net.mean()), "se_bps": se,
            "win": float((net > 0).mean()), "random_bps": float(pool.mean()) if len(pool) else float("nan"),
            "p": float(np.mean(pool >= net.mean())) if len(pool) else float("nan"),
            "detectable_bps": 1.96 * se}


def collect_signals(d: Dict, events, fvgs, obs, k: int = SWING_K) -> Dict[str, List[Tuple[int, int]]]:
    """Every historical occurrence of each setup, at the bar it first became knowable."""
    out: Dict[str, List[Tuple[int, int]]] = {"BOS": [], "CHoCH": [], "FVG": [], "order block": []}
    for e in events:
        out[e["kind"]].append((e["bar"], e["dir"]))
    for g in fvgs:
        out["FVG"].append((g["bar"], g["dir"]))
    for o in obs:
        out["order block"].append((o["known_at"], o["dir"]))
    return out


# ---------------------------------------------------------------- the live read

def analyse(d: Dict, horizon: int = 10, cost_bps: float = 2.0, rates: bool = True) -> Dict:
    o, h, l, c = d["open"], d["high"], d["low"], d["close"]
    e = d["epoch"]
    now = len(c) - 1
    events = structure_events(h, l, c)
    gaps = fair_value_gaps(h, l)
    obs = order_blocks(o, h, l, c, events)
    pools = liquidity_pools(h, l)
    rng_ = dealing_range(h, l, now)
    recent = [x for x in events if x["bar"] <= now][-3:]
    trend = recent[-1]["dir"] if recent else 0
    live_gaps = [g for g in gap_filled(gaps, h, l, now) if now - g["bar"] <= 50]
    live_obs = [x for x in obs if now - x["known_at"] <= 50]
    live_pools = [p for p in pools if p["known_at"] <= now and now - p["known_at"] <= 80]
    res = {"now": now, "price": float(c[now]), "epoch": float(e[now]),
           "killzone": killzone(e[now]), "trend": trend, "events": recent,
           "range": rng_, "gaps": live_gaps[-4:], "blocks": live_obs[-3:], "pools": live_pools[-4:],
           "horizon": horizon, "cost_bps": cost_bps, "bars": len(c)}
    if rates:
        sig = collect_signals(d, events, gaps, obs)
        res["rates"] = {name: base_rate(c, s, horizon, cost_bps) for name, s in sig.items()}
    return res


def format_read(r: Dict, symbol: str) -> str:
    t = datetime.fromtimestamp(r["epoch"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    d = {1: "bullish", -1: "bearish", 0: "none"}[r["trend"]]
    L = [f"ICT READ   {symbol}   {t}   price {r['price']:.5g}",
         f"{r['bars']} bars. Killzone: {r['killzone']}.", "",
         f"STRUCTURE      {d}" + (f", last event {r['events'][-1]['kind']} at "
                                  f"{r['events'][-1]['level']:.5g}" if r["events"] else ", no break yet")]
    for ev in r["events"][:-1]:
        L.append(f"               earlier: {ev['kind']} {'up' if ev['dir'] > 0 else 'down'} "
                 f"at {ev['level']:.5g}")
    rg = r["range"]
    L += [f"RANGE          {rg['low']:.5g} to {rg['high']:.5g}; price is {rg['pos'] * 100:.0f}% up it "
          f"({rg['zone']})",
          f"               OTE {rg['ote'][0]:.5g} to {rg['ote'][1]:.5g}"]
    if r["gaps"]:
        L.append("OPEN FVGs")
        for g in r["gaps"]:
            L.append(f"               {'bullish' if g['dir'] > 0 else 'bearish'} "
                     f"{g['bottom']:.5g} to {g['top']:.5g}  ({r['now'] - g['bar']} bars ago)")
    else:
        L.append("OPEN FVGs      none unfilled in the last 50 bars")
    if r["blocks"]:
        L.append("ORDER BLOCKS")
        for b in r["blocks"]:
            L.append(f"               {'bullish' if b['dir'] > 0 else 'bearish'} "
                     f"{b['bottom']:.5g} to {b['top']:.5g}  (from the {b['kind']})")
    if r["pools"]:
        L.append("LIQUIDITY")
        for p in r["pools"]:
            L.append(f"               {p['side']} at {p['level']:.5g}")
    if "rates" in r:
        L += ["", f"WHAT THESE HAVE BEEN WORTH on this symbol, {r['horizon']} bars forward, "
                  f"net of {r['cost_bps']:.1f} bps",
              "setup           n     mean      win   random     p    floor"]
        for name, v in r["rates"].items():
            if not v.get("enough"):
                L.append(f"{name:<14} {v['n']:>4}   too few occurrences to measure")
                continue
            L.append(f"{name:<14} {v['n']:>4}  {v['mean_bps']:+7.2f}  {v['win'] * 100:>3.0f}%  "
                     f"{v['random_bps']:+7.2f}  {v['p']:.3f}  {v['detectable_bps']:.2f}")
        good = [n for n, v in r["rates"].items()
                if v.get("enough") and v["mean_bps"] > 0 and v["p"] < 0.05]
        L += [""]
        if good:
            L += [f"{', '.join(good)} beat random entries here. One symbol and one horizon is not a "
                  f"finding:",
                  "re-run on another symbol and another stretch before acting on it."]
        else:
            L += ["None of these beat random entries after the spread on this symbol.",
                  "Use the read as a description of where price is, not as a reason to take the trade."]
    return "\n".join(L)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbol", default="BOOM500")
    ap.add_argument("--gran", type=int, default=60)
    ap.add_argument("--pages", type=int, default=20)
    ap.add_argument("--horizon", type=int, default=10, help="bars forward for the base rates")
    ap.add_argument("--cost-bps", type=float, default=2.0)
    ap.add_argument("--no-rates", action="store_true")
    ap.add_argument("--csv")
    a = ap.parse_args(argv)
    from analysis_checker import candles, trials, walk_forward as wf
    d = candles.load_ohlc_csv(a.csv) if a.csv else wf.load_bars(a.symbol, a.gran, a.pages)
    r = analyse(d, a.horizon, a.cost_bps, rates=not a.no_rates)
    if not a.no_rates:
        trials.record(f"ict {a.symbol}", 4)
    print()
    print(format_read(r, a.symbol))
    if not a.no_rates:
        print()
        print(trials.line())


if __name__ == "__main__":
    main()
