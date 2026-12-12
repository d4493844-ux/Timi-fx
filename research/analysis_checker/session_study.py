#!/usr/bin/env python3
"""
Does gold earn its return overnight rather than in New York hours?

Blose, Gondhalekar and Kort (Journal of Economics and Finance 42, 2018) report that over about thirty years
to 2015, overnight gold returns were significantly positive and New York day returns significantly negative,
across futures, the London fix, miners and funds, in rising and falling markets. A later practitioner check
on GLD found overnight-only earning about 11.4% a year against 11.8% for buy-and-hold, with the day session
flat, which is a very different claim.

No intraday data is needed. Daily OHLC already contains the split:

    overnight  = open[t] / close[t-1] - 1      the hours the exchange was shut
    day        = close[t] / open[t]   - 1      the New York session

THE QUESTION THIS ASKS, WHICH IS NOT THE OBVIOUS ONE
    "Overnight returns are positive" is not an edge if gold simply went up: holding any slice of a rising
    asset is positive. The benchmark here is therefore BUY AND HOLD, not zero. Two things would be real:

      1. the day leg is reliably NEGATIVE, so it can be shorted, and
      2. overnight-only beats buy-and-hold AFTER the cost of trading it every single day.

    That second condition is where this usually dies, and the report does the arithmetic explicitly. Buy and
    hold pays one spread. Overnight-only pays one round trip a day, about 252 a year, so at a 3 bps round
    trip it starts the year 7.6% behind. A strategy that captures the same return in fewer hours has not
    earned anything; it has merely spent less time exposed, and it paid 7.6% for the privilege.

INSTRUMENT
    GLD is the right default. Its open and close are a real 9:30-16:00 New York session, so the split means
    what the paper means. GC=F is nearly 24-hour, and its "open" is an arbitrary line in a continuous tape,
    which makes the same arithmetic measure something else.

    python3 research/analysis_checker/session_study.py --symbol GLD
    python3 research/analysis_checker/session_study.py --symbol GLD --cost-bps 3
    python3 research/analysis_checker/session_study.py --csv data/GLD_1d.csv
"""
import argparse
import os
import sys
from datetime import datetime, timezone
from typing import Dict, Optional, Sequence

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TRADING_DAYS = 252


def split_sessions(epoch: Sequence[float], open_: Sequence[float], close: Sequence[float]) -> Dict:
    """Overnight and day legs from daily bars. The first bar has no prior close, so it is dropped."""
    e, o, c = np.asarray(epoch, float), np.asarray(open_, float), np.asarray(close, float)
    k = np.argsort(e)
    e, o, c = e[k], o[k], c[k]
    good = np.isfinite(o) & np.isfinite(c) & (o > 0) & (c > 0)
    e, o, c = e[good], o[good], c[good]
    if len(e) < 3:
        raise ValueError(f"only {len(e)} usable daily bars")
    overnight = o[1:] / c[:-1] - 1.0
    day = c[1:] / o[1:] - 1.0
    return {"epoch": e[1:], "overnight": overnight, "day": day, "total": (1 + overnight) * (1 + day) - 1.0,
            "n": len(overnight)}


def leg_stats(r: np.ndarray) -> Dict:
    a = np.asarray(r, float)
    n = len(a)
    if n < 2:
        return {"n": n, "mean_bps": float("nan"), "t": float("nan"), "ann_pct": float("nan")}
    m = float(a.mean())
    se = float(a.std(ddof=1) / np.sqrt(n))
    return {"n": n, "mean_bps": m * 1e4, "se_bps": se * 1e4, "t": m / se if se > 0 else 0.0,
            "win": float((a > 0).mean()), "ann_pct": ((1 + m) ** TRADING_DAYS - 1) * 100,
            "detectable_bps": 1.96 * se * 1e4}


def paired_t(a: np.ndarray, b: np.ndarray) -> Dict:
    """Overnight against day on the same calendar day, which removes the days gold simply moved."""
    d = np.asarray(a, float) - np.asarray(b, float)
    n = len(d)
    se = float(d.std(ddof=1) / np.sqrt(n)) if n > 1 else float("nan")
    m = float(d.mean())
    return {"n": n, "diff_bps": m * 1e4, "se_bps": se * 1e4, "t": m / se if se > 0 else 0.0}


def compound(r: np.ndarray, cost: float, trades_per_period: float = 1.0) -> float:
    """Annualised percent after paying `cost` (a fraction, round trip) on every period traded."""
    net = np.asarray(r, float) - cost * trades_per_period
    if len(net) == 0:
        return float("nan")
    years = len(net) / TRADING_DAYS
    growth = float(np.sum(np.log1p(np.clip(net, -0.99, None))))
    return (np.exp(growth / years) - 1) * 100 if years > 0 else float("nan")


def study(epoch, open_, close, cost_bps: float = 3.0) -> Dict:
    s = split_sessions(epoch, open_, close)
    cost = cost_bps / 1e4
    on, dy, tot = s["overnight"], s["day"], s["total"]
    years = sorted({datetime.fromtimestamp(t, timezone.utc).year for t in s["epoch"]})
    by_year = {}
    for y in years:
        m = np.array([datetime.fromtimestamp(t, timezone.utc).year == y for t in s["epoch"]])
        if m.sum() >= 20:
            by_year[y] = {"n": int(m.sum()), "on_bps": float(on[m].mean() * 1e4),
                          "day_bps": float(dy[m].mean() * 1e4)}
    return {"n": s["n"], "start": float(s["epoch"][0]), "end": float(s["epoch"][-1]),
            "cost_bps": cost_bps,
            "overnight": leg_stats(on), "day": leg_stats(dy), "total": leg_stats(tot),
            "paired": paired_t(on, dy),
            # buy and hold pays the spread once; anything daily pays it every day
            "hold_pct": compound(tot, cost, 1.0 / len(tot)),
            "overnight_pct": compound(on, cost, 1.0),
            "overnight_gross_pct": compound(on, 0.0, 0.0),
            "short_day_pct": compound(-dy, cost, 1.0),
            "short_day_gross_pct": compound(-dy, 0.0, 0.0),
            "both_pct": compound(on - dy, cost, 2.0),
            "cost_drag_pct": (1 - (1 - cost) ** TRADING_DAYS) * 100,
            "by_year": by_year}


def format_study(r: Dict, symbol: str) -> str:
    d, o = r["day"], r["overnight"]
    day = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")  # noqa: E731
    L = [f"SESSION STUDY  {symbol}   {r['n']} trading days, {day(r['start'])} to {day(r['end'])}",
         f"round trip assumed {r['cost_bps']:.1f} bps", "",
         f"overnight (close to open)   {o['mean_bps']:+7.3f} bps/day  (t {o['t']:+5.2f})  "
         f"{o['ann_pct']:+7.2f}%/yr gross",
         f"New York day (open->close)  {d['mean_bps']:+7.3f} bps/day  (t {d['t']:+5.2f})  "
         f"{d['ann_pct']:+7.2f}%/yr gross",
         f"difference, same days       {r['paired']['diff_bps']:+7.3f} bps  "
         f"(t {r['paired']['t']:+5.2f})",
         f"this sample can only detect a leg above {max(o['detectable_bps'], d['detectable_bps']):.2f} bps",
         "",
         "AFTER COSTS, AGAINST BUY AND HOLD",
         f"  buy and hold                {r['hold_pct']:+7.2f}%/yr",
         f"  overnight only              {r['overnight_pct']:+7.2f}%/yr   "
         f"(gross {r['overnight_gross_pct']:+.2f}%, minus {r['cost_drag_pct']:.1f}% of daily round trips)",
         f"  short the day session       {r['short_day_pct']:+7.2f}%/yr   "
         f"(gross {r['short_day_gross_pct']:+.2f}%)",
         f"  long overnight, short day   {r['both_pct']:+7.2f}%/yr   (two round trips a day)", ""]
    beats = r["overnight_pct"] > r["hold_pct"]
    day_short_works = d["mean_bps"] + 1.96 * d["se_bps"] < -r["cost_bps"]
    if day_short_works:
        L += ["The day leg is negative by more than the round trip, so it can be shorted on its own. That is",
              "the real claim in the paper and it survives here. Re-run on a different stretch before"
              "trusting it."]
    else:
        L += ["The day leg is NOT negative by more than the round trip, so there is nothing to short.",
              f"It would need to average below {-r['cost_bps']:.1f} bps and the interval reaches "
              f"{d['mean_bps'] + 1.96 * d['se_bps']:+.2f} bps."]
    if not beats:
        L += ["", "Overnight-only does not beat buy and hold after costs. Capturing a similar return in fewer",
              "hours is not an edge: it is less exposure, bought with a daily round trip. The practitioner",
              "check found the same thing (about 11.4% against 11.8%)."]
    else:
        L += ["", "Overnight-only beats buy and hold after costs, which is the stronger of the two claims.",
              "Check it holds year by year below before believing it."]
    L += ["", "year      days   overnight      day"]
    for y, v in r["by_year"].items():
        L.append(f"{y}    {v['n']:>6}    {v['on_bps']:+8.2f}  {v['day_bps']:+8.2f}")
    pos = sum(1 for v in r["by_year"].values() if v["day_bps"] < 0)
    L += ["", f"day leg negative in {pos} of {len(r['by_year'])} years."]
    return "\n".join(L)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbol", default="GLD", help="Yahoo ticker; GLD has a real New York session")
    ap.add_argument("--csv", help="a daily OHLC csv instead of downloading")
    ap.add_argument("--cost-bps", type=float, default=3.0, help="round trip in bps")
    ap.add_argument("--start", default="2004-11-18", help="GLD's first day")
    a = ap.parse_args(argv)
    from analysis_checker import candles, trials
    if a.csv:
        d = candles.load_ohlc_csv(a.csv)
    else:
        try:
            import yfinance as yf
        except ImportError:
            raise SystemExit("pip install --user --break-system-packages yfinance")
        print(f"downloading {a.symbol} daily from {a.start} ...", flush=True)
        df = yf.download(a.symbol, start=a.start, progress=False, auto_adjust=False)
        if df is None or len(df) == 0:
            raise SystemExit(f"no data came back for {a.symbol}")
        if hasattr(df.columns, "get_level_values"):
            df.columns = df.columns.get_level_values(0)
        d = {"epoch": np.array([t.timestamp() for t in df.index]),
             "open": df["Open"].to_numpy(float), "close": df["Close"].to_numpy(float)}
    r = study(d["epoch"], d["open"], d["close"], a.cost_bps)
    trials.record(f"session study {a.symbol}", 4)
    print()
    print(format_study(r, a.symbol))
    print()
    print(trials.line())


if __name__ == "__main__":
    main()
