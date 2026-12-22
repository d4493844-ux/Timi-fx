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


# ---------------------------------------------------------------- hour of day

ASIAN_UTC = (1, 8)        # Shanghai Gold Exchange runs 01:00-07:30 UTC; India overlaps it


def hour_profile(epoch: Sequence[float], close: Sequence[float], tz_offset: int = 0) -> Dict:
    """Mean return in each clock hour, with a detection floor for each one.

    Donati and Jung describe gold as having a "hat-shaped" day: rising through eastern trading hours and
    falling the rest. Testing one guessed session boundary would be a single test on a shape nobody has
    pinned down. Profiling all 24 hours instead tests the shape itself, and a real hat shows up as adjacent
    hours agreeing - which is far harder to produce by chance than one hour clearing a threshold."""
    e, c = np.asarray(epoch, float), np.asarray(close, float)
    k = np.argsort(e)
    e, c = e[k], c[k]
    good = np.isfinite(c) & (c > 0)
    e, c = e[good], c[good]
    if len(e) < 48:
        raise ValueError(f"only {len(e)} usable bars; this needs intraday history")
    r = np.diff(np.log(c))
    te = e[1:]
    gap = float(np.median(np.diff(e)))
    r = np.where(np.diff(e) > 4 * gap, np.nan, r)        # drop returns that span a market closure
    hours = ((te + tz_offset * 3600) // 3600 % 24).astype(int)
    daykey = ((te + tz_offset * 3600) // 86400).astype(int)
    out = {}
    for h in range(24):
        m = (hours == h) & np.isfinite(r)
        if m.sum() < 20:
            continue
        per_day: Dict[int, float] = {}
        for d, v in zip(daykey[m], r[m]):
            per_day[int(d)] = per_day.get(int(d), 0.0) + float(v)
        a = np.array(list(per_day.values()))
        se = float(a.std(ddof=1) / np.sqrt(len(a))) if len(a) > 1 else float("nan")
        out[h] = {"n": len(a), "mean_bps": float(a.mean()) * 1e4, "se_bps": se * 1e4,
                  "t": float(a.mean()) / se if se > 0 else 0.0, "detectable_bps": 1.96 * se * 1e4,
                  "obs": a}
    return {"hours": out, "gran_sec": gap, "tz_offset": tz_offset}


def pooled_contrast(prof: Dict, a_hours: Sequence[int], b_hours: Sequence[int]) -> Dict:
    """Mean return PER HOUR in one block against the other, pooling every observation.

    Summing a block and adding the standard errors in quadrature answers "how many bps does this block
    earn in total", and its error grows with the square root of the number of hours in it - which made the
    first version of this contrast about three times less sensitive than the data allows. Pooling the
    observations instead asks whether an hour drawn from one block differs from an hour drawn from the
    other, which is the claim a "hat shape" actually makes."""
    h = prof["hours"]
    a = np.concatenate([h[x]["obs"] for x in a_hours if x in h]) if any(x in h for x in a_hours) \
        else np.zeros(0)
    b = np.concatenate([h[x]["obs"] for x in b_hours if x in h]) if any(x in h for x in b_hours) \
        else np.zeros(0)
    if len(a) < 2 or len(b) < 2:
        return {"ok": False}
    ma, mb = float(a.mean()) * 1e4, float(b.mean()) * 1e4
    se = float(np.sqrt(a.var(ddof=1) / len(a) + b.var(ddof=1) / len(b))) * 1e4
    return {"ok": True, "n_a": len(a), "n_b": len(b), "a_bps": ma, "b_bps": mb, "diff_bps": ma - mb,
            "se_bps": se, "t": (ma - mb) / se if se > 0 else 0.0, "detectable_bps": 1.96 * se}


def session_contrast(prof: Dict, a_hours: Sequence[int], b_hours: Sequence[int]) -> Dict:
    """Does one block of hours beat another? Summed, with the standard errors added in quadrature."""
    h = prof["hours"]
    a = [h[x] for x in a_hours if x in h]
    b = [h[x] for x in b_hours if x in h]
    if not a or not b:
        return {"ok": False}
    ma, mb = sum(x["mean_bps"] for x in a), sum(x["mean_bps"] for x in b)
    sa = float(np.sqrt(sum(x["se_bps"] ** 2 for x in a)))
    sb = float(np.sqrt(sum(x["se_bps"] ** 2 for x in b)))
    se = float(np.sqrt(sa ** 2 + sb ** 2))
    return {"ok": True, "a_bps": ma, "b_bps": mb, "diff_bps": ma - mb, "se_bps": se,
            "t": (ma - mb) / se if se > 0 else 0.0, "detectable_bps": 1.96 * se,
            "a_hours": len(a), "b_hours": len(b)}


def format_profile(prof: Dict, symbol: str, asian=ASIAN_UTC) -> str:
    h = prof["hours"]
    if not h:
        return f"{symbol}: no hour had enough observations."
    L = [f"HOUR OF DAY  {symbol}   {prof['gran_sec'] / 60:.0f}-minute bars, UTC",
         "hour    days    mean      floor      t"]
    for k in sorted(h):
        v = h[k]
        bar = "#" * min(28, int(abs(v["mean_bps"]) * 4))
        L.append(f"{k:02d}:00  {v['n']:>5}  {v['mean_bps']:+7.3f}  +/-{v['detectable_bps']:5.2f}  "
                 f"{v['t']:+5.2f}  {bar}")
    east = list(range(asian[0], asian[1]))
    rest = [x for x in range(24) if x not in east]
    c = session_contrast(prof, east, rest)
    p = pooled_contrast(prof, east, rest)
    L.append("")
    if p.get("ok"):
        L += ["PER HOUR, pooled (the sensitive test: is an eastern hour different from any other hour?)",
              f"  eastern {asian[0]:02d}:00-{asian[1]:02d}:00 UTC   {p['a_bps']:+7.3f} bps/hour  "
              f"({p['n_a']} observations)",
              f"  the rest of the day    {p['b_bps']:+7.3f} bps/hour  ({p['n_b']} observations)",
              f"  difference             {p['diff_bps']:+7.3f} bps/hour  (t {p['t']:+5.2f}); resolves a gap "
              f"above {p['detectable_bps']:.2f} bps/hour", ""]
    if c["ok"]:
        L += ["BLOCK TOTAL (what the block earns in bps a day; its error grows with the hours in it)",
              f"  eastern hours  {c['a_bps']:+7.3f} bps",
              f"  the rest       {c['b_bps']:+7.3f} bps",
              f"  difference     {c['diff_bps']:+7.3f} bps  (t {c['t']:+5.2f}); "
              f"resolves a gap above {c['detectable_bps']:.2f} bps"]
        if abs(p.get("t", 0.0)) < 2:
            L += ["", "No hat shape. The pooled test is the one to read: it says an eastern hour is no "
                  "different",
                  f"from any other hour, to within {p.get('detectable_bps', float('nan')):.2f} bps. The "
                  "thesis claims a STEADY rise",
                  "through those hours, so check the table: a real one shows neighbouring hours agreeing."]
        else:
            L += ["", "A hat shape is present on the pooled test. Check the eastern hours agree with each "
                  "other in",
                  "the table rather than one hour carrying the block, then re-run on a different stretch."]
    east_signs = [np.sign(h[x]["mean_bps"]) for x in east if x in h]
    if east_signs:
        agree = max(east_signs.count(1), east_signs.count(-1))
        L += ["", f"of the {len(east_signs)} eastern hours, {agree} point the same way; a steady rise needs "
                  f"nearly all of them."]
    hits = sum(1 for v in h.values() if abs(v["t"]) > 1.96)
    L += ["", f"{hits} of {len(h)} hours individually clear t = 1.96; about {len(h) * 0.05:.1f} would by "
              f"chance alone.",
          "One hour clearing means little. A run of neighbouring hours pointing the same way means a lot."]
    return "\n".join(L)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbol", default="GLD", help="Yahoo ticker; GLD has a real New York session")
    ap.add_argument("--csv", help="a daily OHLC csv instead of downloading")
    ap.add_argument("--cost-bps", type=float, default=3.0, help="round trip in bps")
    ap.add_argument("--start", default="2004-11-18", help="GLD's first day")
    ap.add_argument("--hours", action="store_true",
                    help="hour-of-day profile instead; needs intraday bars via --deriv or --csv")
    ap.add_argument("--deriv", help="Deriv symbol for intraday bars, e.g. frxXAUUSD")
    ap.add_argument("--gran", type=int, default=3600)
    ap.add_argument("--pages", type=int, default=30)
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
    if a.hours or a.deriv:
        if a.deriv:
            from analysis_checker import walk_forward as wf
            print(f"loading {a.deriv} {a.gran}s candles ...", flush=True)
            d = wf.load_bars(a.deriv, a.gran, a.pages)
        prof = hour_profile(d["epoch"], d["close"])
        trials.record(f"hour profile {a.deriv or a.symbol}", 24)
        print()
        print(format_profile(prof, a.deriv or a.symbol))
        print()
        print(trials.line())
        return
    r = study(d["epoch"], d["open"], d["close"], a.cost_bps)
    trials.record(f"session study {a.symbol}", 4)
    print()
    print(format_study(r, a.symbol))
    print()
    print(trials.line())


if __name__ == "__main__":
    main()
