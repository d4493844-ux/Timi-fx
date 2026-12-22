#!/usr/bin/env python3
"""
Edge 1: the dollar reversal around benchmark fixes, tested on Deriv's own prices and spread.

Krohn, Mueller and Whelan (Journal of Finance 79(1), 2024) find the dollar rises in the hours before the
Tokyo, ECB and London fixes and falls after them: about 4.1 bps a day gross in the Tokyo window over
1999-2019. The paper's own conclusion is the reason this needs testing rather than trading - a trader who
crosses the bid-ask loses on AUD and roughly breaks even on GBP, and only a liquidity provider earns. So the
whole question is whether the gross effect survives Deriv's specific spread, which is exactly what the paper
cannot answer and a measurement here can.

Nothing external is needed. A fix is a clock time, so the windows come from the candle timestamps alone.

  tokyo   09:55 Asia/Tokyo     - Japan has no daylight saving, so this is always 00:55 UTC
  ecb     14:15 Europe/Berlin  - shifts with European daylight saving
  london  16:00 Europe/London  - shifts with British daylight saving

Three things the report insists on, because the effect is small enough that each one can flip the answer:

  NET OF SPREAD   a round trip is charged on every window, since the gross effect is about one spread wide.
  AGAINST A NULL  the same window lengths at randomly chosen times of day. A time-of-day effect has to beat
                  other times of day, not merely be non-zero.
  YEAR BY YEAR    the paper reports the effect weakening after 2014 and an FCA study finds the London fix
                  reversal gone from 2015, after the fix window was widened from one minute to five. A rule
                  that only works in the full sample is a rule that used to work.

    python3 research/analysis_checker/clock_study.py --symbols frxUSDJPY --fix tokyo
    python3 research/analysis_checker/clock_study.py --symbols frxEURUSD,frxGBPUSD --fix london --pre 120
"""
import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from zoneinfo import ZoneInfo
except ImportError:                                    # pragma: no cover
    ZoneInfo = None

# name -> (tz, hour, minute) in local time at the fixing centre
FIXES = {"tokyo": ("Asia/Tokyo", 9, 55),
         "ecb": ("Europe/Berlin", 14, 15),
         "london": ("Europe/London", 16, 0),
         "gold_am": ("Europe/London", 10, 30),      # LBMA auction, post-2015 electronic
         "gold_pm": ("Europe/London", 15, 0)}

# Japanese public holidays. Settlement that falls on one moves to the business day before, so these shift
# which days carry importer flow. 2025-2027 only; a date outside that range is treated as a working day and
# the report says so. A wrong entry moves at most a handful of days out of about 70 gotobi days a year.
JP_HOLIDAYS = {
    "2025-01-01", "2025-01-13", "2025-02-11", "2025-02-23", "2025-02-24", "2025-03-20", "2025-04-29",
    "2025-05-03", "2025-05-04", "2025-05-05", "2025-05-06", "2025-07-21", "2025-08-11", "2025-09-15",
    "2025-09-23", "2025-10-13", "2025-11-03", "2025-11-23", "2025-11-24",
    "2026-01-01", "2026-01-12", "2026-02-11", "2026-02-23", "2026-03-20", "2026-04-29", "2026-05-03",
    "2026-05-04", "2026-05-05", "2026-05-06", "2026-07-20", "2026-08-11", "2026-09-21", "2026-09-22",
    "2026-09-23", "2026-10-12", "2026-11-03", "2026-11-23",
    "2027-01-01", "2027-01-11", "2027-02-11", "2027-02-23", "2027-03-21", "2027-03-22", "2027-04-29",
    "2027-05-03", "2027-05-04", "2027-05-05", "2027-07-19", "2027-08-11", "2027-09-20", "2027-09-23",
    "2027-10-11", "2027-11-03", "2027-11-23"}
JP_YEARS = (2025, 2027)


def _is_bank_holiday(d) -> bool:
    """Japanese BANK holidays, which is what settlement follows. The Banking Act closes banks on
    31 December to 3 January as well as on the public holidays, so a settlement nominally due in that
    window moves back to 30 December or earlier. Missing this put the January and December settlement
    days one to four days out."""
    if (d.month == 12 and d.day == 31) or (d.month == 1 and d.day <= 3):
        return True
    return d.isoformat() in JP_HOLIDAYS


def _is_workday(d) -> bool:
    return d.weekday() < 5 and not _is_bank_holiday(d)


def gotobi_days(year: int, month: int) -> set:
    """Japanese settlement days: the 5th, 10th, 15th, 20th, 25th and the month end, each pulled back to the
    business day on or before it when it is a weekend or a public holiday.

    Importers settle foreign-currency invoices on these dates and buy dollars into the 9:55 Tokyo fix. It is
    a commercial flow that has to happen, which is the category that survives being published."""
    import calendar
    last = calendar.monthrange(year, month)[1]
    out = set()
    for nominal in (5, 10, 15, 20, 25, last):
        d = datetime(year, month, min(nominal, last)).date()
        for _ in range(12):          # New Year can need a run of 5 or more days
            if _is_workday(d):
                out.add(d)
                break
            d -= timedelta(days=1)
    return out


def is_gotobi(epoch: float) -> bool:
    """Judged on the Tokyo calendar date, because that is where the settlement happens."""
    d = datetime.fromtimestamp(epoch, ZoneInfo("Asia/Tokyo")).date()
    return d in gotobi_days(d.year, d.month)


def fix_epoch(day: datetime, fix: str) -> float:
    """UTC epoch of the fix on a given UTC date. Daylight saving is handled by the zone, not by hand."""
    tzname, hh, mm = FIXES[fix]
    if ZoneInfo is None:
        raise RuntimeError("this needs Python 3.9 or newer for zoneinfo")
    tz = ZoneInfo(tzname)
    local = datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz)
    return local.timestamp()


def fix_epochs(epochs: Sequence[float], fix: str) -> List[float]:
    """One fix instant per local day covered by the data, in UTC epoch seconds."""
    tzname, _, _ = FIXES[fix]
    tz = ZoneInfo(tzname)
    lo = datetime.fromtimestamp(min(epochs), timezone.utc).astimezone(tz).date()
    hi = datetime.fromtimestamp(max(epochs), timezone.utc).astimezone(tz).date()
    out, d = [], lo
    while d <= hi:
        out.append(fix_epoch(datetime(d.year, d.month, d.day), fix))
        d += timedelta(days=1)
    return out


def window_return(epochs: np.ndarray, closes: np.ndarray, t0: float, t1: float,
                  max_gap: float = 900.0) -> Optional[float]:
    """Simple return between the last price at or before t0 and the last at or before t1, in bps.

    Returns None when either end is more than `max_gap` seconds stale, so a weekend or a market closure
    cannot be silently priced as if it were a window."""
    i = int(np.searchsorted(epochs, t0, side="right")) - 1
    j = int(np.searchsorted(epochs, t1, side="right")) - 1
    if i < 0 or j < 0 or j <= i:
        return None
    if t0 - epochs[i] > max_gap or t1 - epochs[j] > max_gap:
        return None
    return float((closes[j] / closes[i] - 1.0) * 1e4)


def collect(epochs: np.ndarray, closes: np.ndarray, fix: str, pre_min: int, post_min: int,
            max_gap: float = 900.0) -> Dict:
    """Pre-fix and post-fix returns for every day in the data."""
    rows = []
    for t in fix_epochs(epochs, fix):
        pre = window_return(epochs, closes, t - pre_min * 60, t, max_gap)
        post = window_return(epochs, closes, t, t + post_min * 60, max_gap)
        if pre is None or post is None:
            continue
        rows.append({"fix_epoch": t, "pre_bps": pre, "post_bps": post, "gotobi": is_gotobi(t),
                     "year": datetime.fromtimestamp(t, timezone.utc).year})
    return {"rows": rows, "days": len(rows)}


def random_windows(epochs: np.ndarray, closes: np.ndarray, n: int, pre_min: int, post_min: int,
                   fix: str, avoid_min: int = 180, seed: int = 71) -> Dict:
    """The null: the same two window lengths, back to back, at random times of day away from the fix.

    A time-of-day effect has to beat OTHER times of day. Comparing against zero would credit the strategy
    for any drift the pair happens to have."""
    rng = np.random.default_rng(seed)
    avoid = np.array(fix_epochs(epochs, fix))
    lo, hi = float(epochs[0]) + pre_min * 60, float(epochs[-1]) - post_min * 60
    rows, tries = [], 0
    while len(rows) < n and tries < n * 60:
        tries += 1
        t = float(rng.uniform(lo, hi))
        if np.min(np.abs(avoid - t)) < avoid_min * 60:
            continue
        pre = window_return(epochs, closes, t - pre_min * 60, t)
        post = window_return(epochs, closes, t, t + post_min * 60)
        if pre is None or post is None:
            continue
        rows.append({"pre_bps": pre, "post_bps": post})
    return {"rows": rows, "n": len(rows)}


def stats(vals: Sequence[float]) -> Dict:
    a = np.asarray(vals, float)
    n = len(a)
    if n < 2:
        return {"n": n, "mean": float("nan"), "se": float("nan"), "t": float("nan")}
    m, se = float(a.mean()), float(a.std(ddof=1) / np.sqrt(n))
    return {"n": n, "mean": m, "se": se, "t": m / se if se > 0 else 0.0,
            "win": float((a > 0).mean())}


def study(epochs: Sequence[float], closes: Sequence[float], fix: str, pre_min: int = 120,
          post_min: int = 120, spread_bps: float = 1.0, seed: int = 71,
          max_gap: Optional[float] = None, target_bps: float = 4.1) -> Dict:
    """The trade the paper describes: long USD into the fix, short USD out of it.

    `strategy_bps` is pre + post with the post leg sign-flipped, which is the reversal trade. Two round trips
    are charged, one per leg."""
    e, c = np.asarray(epochs, float), np.asarray(closes, float)
    order = np.argsort(e)
    e, c = e[order], c[order]
    gran = float(np.median(np.diff(e))) if len(e) > 2 else 300.0
    max_gap = max_gap if max_gap is not None else max(900.0, 1.5 * gran)
    got = collect(e, c, fix, pre_min, post_min, max_gap)
    rows = got["rows"]
    if len(rows) < 30:
        raise ValueError(f"only {len(rows)} usable fix days; fetch more history")
    pre = np.array([r["pre_bps"] for r in rows])
    post = np.array([r["post_bps"] for r in rows])
    strat = pre - post
    null = random_windows(e, c, max(len(rows) * 3, 300), pre_min, post_min, fix, seed=seed)
    nrows = null["rows"]
    nstrat = np.array([r["pre_bps"] - r["post_bps"] for r in nrows]) if nrows else np.zeros(0)
    cost = 2.0 * spread_bps
    by_year: Dict[int, Dict] = {}
    for y in sorted({r["year"] for r in rows}):
        m = np.array([r["year"] == y for r in rows])
        s = stats(strat[m])
        s["net"] = s["mean"] - cost if s["n"] else float("nan")
        by_year[y] = s
    full = stats(strat)
    gmask = np.array([r["gotobi"] for r in rows], bool)
    g, ng = stats(strat[gmask]), stats(strat[~gmask])
    if g["n"] > 1 and ng["n"] > 1:
        se_d = float(np.sqrt(g["se"] ** 2 + ng["se"] ** 2))
        split = {"gotobi": g, "other": ng, "diff_bps": g["mean"] - ng["mean"], "se_bps": se_d,
                 "t": (g["mean"] - ng["mean"]) / se_d if se_d > 0 else 0.0,
                 "detectable_bps": 1.96 * se_d,
                 "outside_holiday_range": not (JP_YEARS[0] <= datetime.fromtimestamp(
                     rows[0]["fix_epoch"], timezone.utc).year <= JP_YEARS[1])}
    else:
        split = None
    nullst = stats(nstrat) if len(nstrat) else {"n": 0, "mean": float("nan"), "se": float("nan")}
    return {"fix": fix, "pre_min": pre_min, "post_min": post_min, "days": len(rows),
            "pre": stats(pre), "post": stats(post), "strategy": full,
            "net_bps": full["mean"] - cost, "cost_bps": cost, "spread_bps": spread_bps,
            "null": nullst, "by_year": by_year,
            "vs_null_t": ((full["mean"] - nullst["mean"]) /
                          np.sqrt(full["se"] ** 2 + nullst["se"] ** 2)) if nullst["n"] > 1 else float("nan"),
            "detectable_bps": 1.96 * full["se"], "target_bps": target_bps, "gran_sec": gran,
            "max_gap": max_gap,
            "need_days": int(np.ceil(len(rows) * (1.96 * full["se"] / target_bps) ** 2))
            if full["se"] > 0 else 0,
            "split": split, "span_days": (e[-1] - e[0]) / 86400.0}


def format_study(r: Dict, symbol: str) -> str:
    s, n = r["strategy"], r["null"]
    L = [f"FIX WINDOW STUDY  {symbol}  {r['fix']} fix",
         f"{r['days']} fix days over {r['span_days']:.0f} calendar days, "
         f"{r['pre_min']}m before and {r['post_min']}m after", "",
         f"pre-fix move      {r['pre']['mean']:+7.3f} bps  (t {r['pre']['t']:+5.2f})",
         f"post-fix move     {r['post']['mean']:+7.3f} bps  (t {r['post']['t']:+5.2f})",
         f"reversal trade    {s['mean']:+7.3f} bps  (t {s['t']:+5.2f}, win {s['win'] * 100:.0f}%)",
         f"random windows    {n['mean']:+7.3f} bps  (n {n['n']})   difference t = {r['vs_null_t']:+.2f}",
         "",
         f"cost at {r['spread_bps']:.2f} bps spread: {r['cost_bps']:.2f} bps for two round trips",
         f"NET               {r['net_bps']:+7.3f} bps per day"
         + ("   POSITIVE" if r["net_bps"] - 1.96 * s["se"] > 0 else ""),
         f"this sample can only detect an effect above {r['detectable_bps']:.3f} bps", ""]
    if r["detectable_bps"] > r["target_bps"]:
        L += [f"NOT TESTED. The published effect is {r['target_bps']:.1f} bps and this sample cannot resolve",
              f"anything below {r['detectable_bps']:.2f} bps, so a null here is an absence of evidence rather",
              f"than evidence of absence. About {r['need_days']} fix days would settle it; there are "
              f"{r['days']}.", ""]
    sp = r.get("split")
    if sp:
        L += ["GOTOBI SPLIT  (Japanese settlement days: importers buy dollars into the 9:55 fix)",
              f"  gotobi days   {sp['gotobi']['n']:>4}   {sp['gotobi']['mean']:+7.3f} bps  "
              f"(t {sp['gotobi']['t']:+5.2f})",
              f"  other days    {sp['other']['n']:>4}   {sp['other']['mean']:+7.3f} bps  "
              f"(t {sp['other']['t']:+5.2f})",
              f"  difference           {sp['diff_bps']:+7.3f} bps  (t {sp['t']:+5.2f}); this split can only "
              f"resolve a gap above {sp['detectable_bps']:.2f} bps"]
        if sp["detectable_bps"] > abs(sp["diff_bps"]) and abs(sp["t"]) < 2:
            L += ["  UNDERPOWERED. The all-days result above can be diluted by this split without the split "
                  "itself",
                  "  being readable, so neither confirms nor rules out the gotobi flow."]
        if sp["outside_holiday_range"]:
            L += [f"  Note: the Japanese holiday list covers {JP_YEARS[0]}-{JP_YEARS[1]} only; days outside "
                  "that were treated as working days."]
        L += [""]
    L += ["year      days   gross      net     t", ]
    for y, v in r["by_year"].items():
        L.append(f"{y}    {v['n']:>6}  {v['mean']:+7.3f}  {v['net']:+7.3f}  {v['t']:+5.2f}")
    pos = sum(1 for v in r["by_year"].values() if v["net"] > 0)
    L += ["", f"net positive in {pos} of {len(r['by_year'])} years."]
    if r["net_bps"] - 1.96 * s["se"] > 0 and r["vs_null_t"] > 2:
        L += ["", "Survives the spread AND beats random windows. Before trusting it: re-run on a different",
              "stretch, confirm the spread figure against Deriv's specification rather than the default, and",
              "check it holds year by year above. The paper reports the effect weakening after 2014."]
    else:
        reasons = []
        if r["net_bps"] <= 0:
            reasons.append("the spread eats the gross move")
        if not (r["vs_null_t"] > 2):
            reasons.append("it does not beat windows at other times of day")
        if r["detectable_bps"] > r["target_bps"]:
            return "\n".join(L + ["No verdict: see NOT TESTED above. Re-run with more history before reading",
                                  "anything into the numbers."])
        L += ["", "Does not clear: " + " and ".join(reasons) + ".",
              "That matches the paper's own conclusion, which is that a trader crossing the bid-ask loses on",
              "AUD and roughly breaks even on GBP, and only a liquidity provider earns."]
    L += ["", "The post leg is sign-flipped, so a positive reversal number means the pre-fix rise and the",
          "post-fix fall both went as the paper describes. Japanese holidays are not excluded here; the paper",
          "finds the Tokyo effect vanishes on them, so excluding them should STRENGTHEN a real effect and is",
          "the natural next check if this clears."]
    return "\n".join(L)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", default="frxUSDJPY")
    ap.add_argument("--fix", default="tokyo", choices=sorted(FIXES))
    ap.add_argument("--gotobi-only", action="store_true", help="keep only Japanese settlement days")
    ap.add_argument("--pre", type=int, default=120, help="minutes before the fix")
    ap.add_argument("--post", type=int, default=120, help="minutes after")
    ap.add_argument("--gran", type=int, default=300, help="candle size in seconds; the paper uses 5 minutes")
    ap.add_argument("--pages", type=int, default=12)
    ap.add_argument("--spread-bps", type=float, default=1.0, help="one-way, from Deriv's specification table")
    ap.add_argument("--target-bps", type=float, default=4.1,
                    help="the published gross effect, used to judge whether the sample could see it")
    a = ap.parse_args(argv)
    from analysis_checker import trials, walk_forward as wf
    for sym in [s.strip() for s in a.symbols.split(",") if s.strip()]:
        print(f"{sym}: loading {a.gran}s candles ...", flush=True)
        try:
            d = wf.load_bars(sym, a.gran, a.pages)
        except Exception as e:
            print(f"  skipped: {str(e)[:110]}\n")
            continue
        try:
            r = study(d["epoch"], d["close"], a.fix, a.pre, a.post, a.spread_bps,
                      target_bps=a.target_bps)
        except ValueError as e:
            print(f"  {e}\n")
            continue
        trials.record(f"fix study {sym} {a.fix}", 1)
        print()
        print(format_study(r, sym))
        print()
    print(trials.line())


if __name__ == "__main__":
    main()
