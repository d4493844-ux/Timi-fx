#!/usr/bin/env python3
"""
Long-feed rerun: gotobi and the gold hour profile on 1-minute history back to 2000, net of Deriv's spread.

Deriv serves about 366 days of intraday forex. That put the gotobi split's detection floor at 6.80 bps and the
gold hour contrast's at 1.97 bps/hour, both above the published effects, so neither test could say anything.
Free 1-minute FX history runs from 2000. This measures the gross effect there, checks once that the long feed
moves with Deriv's own prices, and charges Deriv's spread on top. It reads files and candles only. It places
no trades and sends no orders.

THE FEED
    HistData.com free 1-minute ASCII bars (bid), downloaded by you in a browser, one ZIP per year (and one per
    month for the current year). USDJPY runs from 2000; XAUUSD from about 2009. Put the ZIPs, unopened, in
        research/analysis_checker/data/histdata/        (data/ is not committed)
    HistData stamps bars in EST with NO daylight saving, so UTC = stamp + 5 hours all year. The transfer check
    scans clock offsets against Deriv, so a wrong time zone shows up as a lag rather than a quiet error.
    Two other shapes load too: a Dukascopy CSV exported from its website in GMT ("Gmt time,Open,High,Low,
    Close,Volume"), and this package's own epoch,open,high,low,close files. The file name must contain the
    symbol (USDJPY or XAUUSD).

WHAT IT RUNS (decided before looking at the long feed)
    1. Transfer check. Deriv frxUSDJPY and frxXAUUSD 15-minute candles against the long feed over the
       overlap: correlation of 15-minute returns at clock lags of -60 to +60 minutes, and the same fix-window
       return measured on both. At or above 0.95 at lag 0, a gross effect measured on the long feed applies
       to Deriv's prices.
    2. Gotobi split at the paper's own window: 415 minutes before the 09:55 Tokyo fix (from 03:00 JST) and
       125 after (to 12:00 JST). Reversal = pre-fix move minus post-fix move. Gotobi days against other days,
       Japanese bank holidays dropped (there is no fix on them), all days against random windows at other
       times of day (the Ito and Yamada all-days claim), split by era because their data shows the fix
       effect fading after 2009, and year by year.
    3. Gold hour-of-day profile, pooled observations per hour as the corrected session_study does: an
       eastern hour (01:00-08:00 UTC) against any other hour, by era, plus the daily long-the-east-block
       trade net of Deriv's spread.

    Every result prints its detection floor (1.96 standard errors) beside it, and says CANNOT RESOLVE
    when the floor sits above the published effect. Costs: --spread is Deriv's quoted bid-ask, which is
    what one round trip costs. The reversal trade is two round trips (long into the fix, short out of it).
    Every cost line is shown again at +50% spread.

    python3 research/analysis_checker/long_feed.py --inventory           # what files are there, what is missing
    python3 research/analysis_checker/long_feed.py                       # transfer check, gotobi, gold hours
    python3 research/analysis_checker/long_feed.py --no-deriv            # skip the Deriv fetch
    python3 research/analysis_checker/long_feed.py --only gotobi --spread USDJPY=0.9
    python3 research/analysis_checker/long_feed.py --feed-dir ~/histdata --eras 2000-2009,2010-2026
"""
import argparse
import io
import os
import re
import sys
import zipfile
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import candles, clock_study as cl, session_study as ss  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
FEED_DIR = os.path.join(DATA_DIR, "histdata")

SYMBOLS = {"USDJPY": {"deriv": "frxUSDJPY", "pip": 0.01, "from": 2000},
           "XAUUSD": {"deriv": "frxXAUUSD", "pip": 0.1, "from": 2009}}
EST_NO_DST = 5 * 3600                 # HistData: EST all year, so UTC = stamp + 5h
GOTOBI_PRE, GOTOBI_POST = 415, 125    # Bessho et al: long 03:00-09:55 JST, short 09:55-12:00 JST
TARGET_FIX_BPS = 1.8                  # Ito and Yamada, all-days Tokyo fix effect
TARGET_GOLD_BPS_HOUR = 1.4            # Donati and Jung, implied per eastern hour
TRANSFER_MIN = 0.95
DEFAULT_ERAS = "2000-2009,2010-2019,2020-2030"
STRESS = 1.5


# ---------------------------------------------------------------- Japanese calendar, 2000 onward

def _nth_monday(y: int, m: int, n: int) -> date:
    d = date(y, m, 1)
    return d + timedelta(days=(7 - d.weekday()) % 7 + 7 * (n - 1))


def _equinox(y: int, spring: bool) -> date:
    """The standard approximation, exact for 1980-2099."""
    base = 20.8431 if spring else 23.2488
    return date(y, 3 if spring else 9, int(base + 0.242194 * (y - 1980) - int((y - 1980) / 4)))


def jp_national_holidays(y: int) -> set:
    """Japanese public holidays for one year, 2000 onward, by rule rather than by list.

    Covers the Happy Monday moves (2000 and 2003), Showa Day (2007), Mountain Day (2016), the Emperor's
    birthday moving from 23 December to 23 February (none in 2019), the 2019 enthronement days, the Olympic
    moves of 2020 and 2021, citizens' holidays (a weekday between two holidays) and substitute holidays."""
    h = {date(y, 1, 1), _nth_monday(y, 1, 2), date(y, 2, 11), _equinox(y, True), date(y, 4, 29),
         date(y, 5, 3), date(y, 5, 5), _equinox(y, False), date(y, 11, 3), date(y, 11, 23)}
    may4 = date(y, 5, 4)
    if y >= 2007 or may4.weekday() not in (6, 0):      # before 2007 a citizens' holiday, not on Sun or Mon
        h.add(may4)
    if y >= 2020:
        h.add(date(y, 2, 23))
    elif y <= 2018:
        h.add(date(y, 12, 23))
    marine = {2020: date(2020, 7, 23), 2021: date(2021, 7, 22)}
    h.add(marine.get(y, _nth_monday(y, 7, 3) if y >= 2003 else date(y, 7, 20)))
    if y >= 2016:
        h.add({2020: date(2020, 8, 10), 2021: date(2021, 8, 8)}.get(y, date(y, 8, 11)))
    h.add(_nth_monday(y, 9, 3) if y >= 2003 else date(y, 9, 15))
    h.add({2020: date(2020, 7, 24), 2021: date(2021, 7, 23)}.get(y, _nth_monday(y, 10, 2)))
    if y == 2019:
        h |= {date(2019, 4, 30), date(2019, 5, 1), date(2019, 5, 2), date(2019, 10, 22)}
    national = set(h)
    for d in sorted(national):                          # citizens' holiday: a weekday between two holidays
        mid = d + timedelta(days=1)
        if mid not in h and (d + timedelta(days=2)) in national and mid.weekday() != 6:
            h.add(mid)
    for d in sorted(national):                          # substitute holiday for one that falls on a Sunday
        if d.weekday() != 6:
            continue
        s = d + timedelta(days=1)
        if y >= 2007:
            while s in h:
                s += timedelta(days=1)
            h.add(s)
        elif s not in h:
            h.add(s)
    return {d for d in h if d.year == y}


def jp_bank_holidays(y: int) -> set:
    """National holidays plus the bank closures of 31 December, 2 and 3 January. Settlement cannot happen on
    any of them, and there is no Tokyo fix."""
    return jp_national_holidays(y) | {date(y, 1, 2), date(y, 1, 3), date(y, 12, 31)}


class JapanCalendar:
    def __init__(self):
        self._hol: Dict[int, set] = {}
        self._got: Dict[Tuple[int, int], set] = {}

    def holidays(self, y: int) -> set:
        if y not in self._hol:
            self._hol[y] = jp_bank_holidays(y)
        return self._hol[y]

    def is_business_day(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays(d.year)

    def gotobi_days(self, y: int, m: int) -> set:
        """The 5th, 10th, 15th, 20th, 25th and month end, each pulled back to the business day on or before
        it, the same convention clock_study uses."""
        import calendar
        last = calendar.monthrange(y, m)[1]
        out = set()
        for nominal in (5, 10, 15, 20, 25, last):
            d = date(y, m, min(nominal, last))
            for _ in range(10):
                if self.is_business_day(d):
                    out.add(d)
                    break
                d -= timedelta(days=1)
        return out

    def is_gotobi(self, d: date) -> bool:
        k = (d.year, d.month)
        if k not in self._got:
            self._got[k] = self.gotobi_days(*k)
        return d in self._got[k]


# ---------------------------------------------------------------- loading the feed

HISTDATA_NAME = re.compile(r"DAT_ASCII_([A-Z]{6})_M1_(\d{4})(\d{2})?", re.I)


def symbol_of(name: str) -> Optional[str]:
    base = os.path.basename(name).upper().replace("-", "").replace("_", "").replace("/", "")
    for s in SYMBOLS:
        if s in base:
            return s
    return None


def parse_histdata(text: str) -> Dict[str, np.ndarray]:
    """HistData ASCII M1: 'YYYYMMDD HHMMSS;open;high;low;close;volume', no header, EST without DST."""
    stamps, rows = [], []
    for line in text.splitlines():
        line = line.strip()
        if len(line) < 20 or not line[:8].isdigit():
            continue
        parts = line.split(";")
        if len(parts) < 5:
            continue
        s = parts[0]
        try:
            vals = [float(x) for x in parts[1:5]]
        except ValueError:
            continue
        stamps.append(f"{s[0:4]}-{s[4:6]}-{s[6:8]}T{s[9:11]}:{s[11:13]}:{s[13:15]}")
        rows.append(vals)
    return _arrays(stamps, rows, EST_NO_DST)


def parse_dukascopy_csv(text: str) -> Dict[str, np.ndarray]:
    """Dukascopy website export: 'Gmt time,Open,High,Low,Close,Volume' then '01.01.2010 00:00:00.000,...'."""
    lines = text.splitlines()
    head = lines[0].lower() if lines else ""
    if "local time" in head:
        raise ValueError("this Dukascopy export is in local time; export it again with GMT selected")
    stamps, rows = [], []
    for line in lines[1:]:
        p = line.strip().split(",")
        if len(p) < 5 or len(p[0]) < 19:
            continue
        s = p[0]
        try:
            vals = [float(x) for x in p[1:5]]
        except ValueError:
            continue
        stamps.append(f"{s[6:10]}-{s[3:5]}-{s[0:2]}T{s[11:19]}")
        rows.append(vals)
    return _arrays(stamps, rows, 0)


def _arrays(stamps: List[str], rows: List[List[float]], offset: int) -> Dict[str, np.ndarray]:
    if not stamps:
        return {k: np.zeros(0) for k in ("epoch", "open", "high", "low", "close")}
    e = np.array(stamps, dtype="datetime64[s]").astype(np.int64).astype(float) + offset
    a = np.asarray(rows, float)
    return {"epoch": e, "open": a[:, 0], "high": a[:, 1], "low": a[:, 2], "close": a[:, 3]}


def parse_text(text: str, name: str) -> Dict[str, np.ndarray]:
    first = text.lstrip()[:200]
    if re.match(r"^\d{8} \d{6};", first):
        return parse_histdata(text)
    if first.lower().startswith(("gmt time", "local time")):
        return parse_dukascopy_csv(text)
    if first.lower().startswith(("epoch", "time", "timestamp")):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as f:
            f.write(text)
            tmp = f.name
        try:
            return candles.load_ohlc_csv(tmp)
        finally:
            os.unlink(tmp)
    raise ValueError(f"{name}: not a HistData, Dukascopy GMT or epoch file")


def feed_files(feed_dir: str, symbol: str) -> List[str]:
    out = []
    for root, _, names in os.walk(feed_dir):
        for n in names:
            if n.lower().endswith((".zip", ".csv")) and symbol_of(n) == symbol:
                out.append(os.path.join(root, n))
    return sorted(out)


def read_file(path: str) -> List[Tuple[str, str]]:
    """(member name, text) for every csv inside a zip, or the file itself."""
    if path.lower().endswith(".zip"):
        out = []
        with zipfile.ZipFile(path) as z:
            for m in z.namelist():
                if m.lower().endswith(".csv"):                   # HistData's .txt is a status report
                    out.append((m, z.read(m).decode("utf-8", "replace")))
        return out
    with open(path, encoding="utf-8", errors="replace") as f:
        return [(os.path.basename(path), f.read())]


def load_feed(symbol: str, feed_dir: str = FEED_DIR, cache_dir: Optional[str] = None,
              verbose: bool = False) -> Dict[str, np.ndarray]:
    """Every file for the symbol, merged, sorted and de-duplicated. Cached as one .npz, rebuilt whenever the
    set of files, their sizes or their times change."""
    files = feed_files(feed_dir, symbol)
    if not files:
        raise FileNotFoundError(f"no {symbol} files in {feed_dir}; run --inventory for what to download")
    sig = "|".join(f"{os.path.basename(p)}:{os.path.getsize(p)}:{int(os.path.getmtime(p))}" for p in files)
    cache_dir = cache_dir or DATA_DIR
    os.makedirs(cache_dir, exist_ok=True)
    cache = os.path.join(cache_dir, f"long_feed_{symbol}.npz")
    if os.path.exists(cache):
        z = np.load(cache, allow_pickle=False)
        if str(z["sig"]) == sig:
            return {k: z[k] for k in ("epoch", "open", "high", "low", "close")}
    parts = []
    for p in files:
        for name, text in read_file(p):
            try:
                d = parse_text(text, name)
            except ValueError as e:
                print(f"  skipped {name}: {e}")
                continue
            if verbose:
                print(f"  {name}: {len(d['epoch'])} bars", flush=True)
            if len(d["epoch"]):
                parts.append(d)
    if not parts:
        raise ValueError(f"no usable bars in the {symbol} files")
    d = {k: np.concatenate([p[k] for p in parts]) for k in parts[0]}
    ok = (d["close"] > 0) & (d["high"] >= d["low"]) & np.isfinite(d["close"])
    d = candles.clean({k: v[ok] for k, v in d.items()})
    np.savez_compressed(cache, sig=np.array(sig), **d)
    return d


def coverage(d: Dict[str, np.ndarray]) -> Dict[int, int]:
    """Trading days with data, per year."""
    days = np.unique((d["epoch"] // 86400).astype(np.int64))
    years = np.array([datetime.fromtimestamp(x * 86400, timezone.utc).year for x in days])
    return {int(y): int((years == y).sum()) for y in np.unique(years)}


def inventory(feed_dir: str, now_year: Optional[int] = None, cache_dir: Optional[str] = None) -> str:
    now_year = now_year or datetime.now(timezone.utc).year
    L = [f"LONG FEED INVENTORY  {feed_dir}", ""]
    for s, meta in SYMBOLS.items():
        files = feed_files(feed_dir, s)
        L.append(f"{s}: {len(files)} file(s)")
        if files:
            try:
                d = load_feed(s, feed_dir, cache_dir)
                cov = coverage(d)
                L.append(f"  {len(d['epoch']):,} bars, {_day(d['epoch'][0])} to {_day(d['epoch'][-1])}")
                L.append("  trading days per year: " + ", ".join(f"{y}:{n}" for y, n in cov.items()))
                thin = [y for y, n in cov.items() if n < 200 and y != now_year]
                if thin:
                    L.append(f"  thin years (under 200 days): {thin}")
                have = set(cov)
            except Exception as e:                     # noqa: BLE001
                L.append(f"  could not read: {e}")
                have = set()
        else:
            have = set()
        missing = [y for y in range(meta["from"], now_year + 1) if y not in have]
        if missing:
            L.append(f"  missing years: {missing}")
            L.append(f"  HistData: 1-minute ASCII, one ZIP per missing year and one per month for {now_year}; "
                     f"any file name containing {s} is read")
        L.append("")
    return "\n".join(L)


def _day(t: float) -> str:
    return datetime.fromtimestamp(float(t), timezone.utc).strftime("%Y-%m-%d")


# ---------------------------------------------------------------- shared pieces

def stats(vals) -> Dict:
    s = cl.stats(vals)
    s["floor"] = 1.96 * s["se"] if s["n"] > 1 else float("nan")
    return s


def diff_stats(a, b) -> Dict:
    sa, sb = stats(a), stats(b)
    if sa["n"] < 2 or sb["n"] < 2:
        return {"ok": False, "a": sa, "b": sb}
    se = float(np.sqrt(sa["se"] ** 2 + sb["se"] ** 2))
    d = sa["mean"] - sb["mean"]
    return {"ok": True, "a": sa, "b": sb, "diff": d, "se": se, "t": d / se if se > 0 else 0.0,
            "floor": 1.96 * se}


def parse_eras(text: str) -> List[Tuple[int, int]]:
    out = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        a, _, b = part.partition("-")
        out.append((int(a), int(b or a)))
    return out


def era_label(e: Tuple[int, int], years: Sequence[int]) -> str:
    lo = max(e[0], min(years)) if len(years) else e[0]
    hi = min(e[1], max(years)) if len(years) else e[1]
    return f"{lo}-{hi}"


def resolves(floor: float, target: float) -> str:
    if not np.isfinite(floor):
        return "no data"
    return "resolves" if floor < target else "CANNOT RESOLVE"


def spread_bps(symbol: str, price: float, overrides: Dict[str, float]) -> Tuple[float, str]:
    """Deriv's quoted spread in bps, from --spread if given, else the pip table the checker already uses."""
    if symbol in overrides:
        return overrides[symbol], "from --spread"
    from analysis_checker import parser as ps
    pips = ps.COST_PIPS.get(symbol, ps.DEFAULT_COST_PIPS)
    bps = pips * SYMBOLS[symbol]["pip"] / price * 1e4
    return bps, (f"{pips:g} pips from parser.COST_PIPS at a price of {price:,.2f}; pass "
                 f"--spread {symbol}=<bps> with Deriv's own figure")


def close_times(d: Dict[str, np.ndarray]) -> np.ndarray:
    """Bars are stamped at their open. The price at time t is the close of the last bar that ENDED by t, so
    windows are measured on open stamp + bar length. Otherwise a 09:55 price would really be 09:56's."""
    return d["epoch"] + candles.granularity(d)


def recent_price(d: Dict[str, np.ndarray], days: int = 365) -> float:
    m = d["epoch"] >= d["epoch"][-1] - days * 86400
    return float(np.median(d["close"][m]))


# ---------------------------------------------------------------- 1. transfer check

def returns_on_grid(d: Dict[str, np.ndarray], gran: int) -> Dict[int, float]:
    e = (d["epoch"] // gran).astype(np.int64)
    c = d["close"]
    ok = np.diff(e) == 1
    r = np.diff(np.log(c))
    return dict(zip(e[1:][ok].tolist(), r[ok].tolist()))


def transfer_check(feed: Dict[str, np.ndarray], deriv: Dict[str, np.ndarray], gran: int = 900,
                   max_lag: int = 4) -> Dict:
    """Do 15-minute returns on the long feed move with Deriv's? Scans clock lags so an offset (a time zone
    error, or a feed stamped at bar close) is found rather than averaged into a lower correlation."""
    f = candles.resample(feed, gran) if candles.granularity(feed) < gran else feed
    dv = candles.resample(deriv, gran) if candles.granularity(deriv) < gran else deriv
    rf, rd = returns_on_grid(f, gran), returns_on_grid(dv, gran)
    lags = {}
    for lag in range(-max_lag, max_lag + 1):
        keys = [k for k in rd if (k + lag) in rf]
        if len(keys) < 200:
            continue
        a = np.array([rd[k] for k in keys])
        b = np.array([rf[k + lag] for k in keys])
        if a.std() == 0 or b.std() == 0:
            continue
        lags[lag] = {"n": len(keys), "corr": float(np.corrcoef(a, b)[0, 1]),
                     "beta": float(np.cov(a, b)[0, 1] / b.var(ddof=1))}
    if not lags:
        return {"ok": False, "why": "fewer than 200 matching 15-minute returns; the two do not overlap"}
    best = max(lags, key=lambda k: lags[k]["corr"])
    z = lags.get(0, {"n": 0, "corr": float("nan"), "beta": float("nan")})
    lo = max(float(feed["epoch"][0]), float(deriv["epoch"][0]))
    hi = min(float(feed["epoch"][-1]), float(deriv["epoch"][-1]))
    return {"ok": True, "lags": lags, "lag0": z, "best_lag": best, "gran": gran,
            "overlap": (lo, hi), "passes": z["corr"] >= TRANSFER_MIN and best == 0}


def window_agreement(feed, deriv, cal: JapanCalendar, pre: int = GOTOBI_PRE, post: int = GOTOBI_POST) -> Dict:
    """The quantity the test actually uses, measured on both feeds on the same days."""
    g = max(candles.granularity(deriv), candles.granularity(feed))
    f = candles.resample(feed, g) if candles.granularity(feed) < g else feed
    dv = candles.resample(deriv, g) if candles.granularity(deriv) < g else deriv
    a = gotobi_rows(close_times(f), f["close"], cal, pre, post)
    b = gotobi_rows(close_times(dv), dv["close"], cal, pre, post)
    bd = {r["fix_epoch"]: r["rev"] for r in b}
    pairs = [(r["rev"], bd[r["fix_epoch"]]) for r in a if r["fix_epoch"] in bd]
    if len(pairs) < 20:
        return {"ok": False, "n": len(pairs)}
    x = np.array(pairs)
    dd = stats(x[:, 1] - x[:, 0])
    return {"ok": True, "n": len(x), "corr": float(np.corrcoef(x[:, 0], x[:, 1])[0, 1]),
            "deriv_minus_feed": dd}


def format_transfer(sym: str, deriv_sym: str, tr: Dict, wa: Optional[Dict]) -> str:
    L = [f"TRANSFER CHECK  {deriv_sym} (Deriv) against the long feed  {sym}"]
    if not tr.get("ok"):
        return "\n".join(L + [f"  not run: {tr.get('why')}"])
    lo, hi = tr["overlap"]
    z = tr["lag0"]
    L += [f"overlap {_day(lo)} to {_day(hi)}, {tr['gran'] // 60}-minute returns",
          f"correlation at lag 0   {z['corr']:.4f}  (n {z['n']}, beta {z['beta']:.3f})",
          "clock lag scan (minutes: correlation)  " +
          "  ".join(f"{k * tr['gran'] // 60:+d}:{v['corr']:.3f}" for k, v in sorted(tr["lags"].items()))]
    if tr["best_lag"] != 0:
        L += [f"WARNING: the best match is at {tr['best_lag'] * tr['gran'] // 60:+d} minutes, not 0. The feed's "
              "clock is off (time zone or bar-close stamps). Fix that before reading any window result."]
    if wa and wa.get("ok"):
        d = wa["deriv_minus_feed"]
        L += [f"fix-window reversal on {wa['n']} shared days: correlation {wa['corr']:.3f}; Deriv minus feed "
              f"{d['mean']:+.3f} bps +/- {d['floor']:.3f}"]
    if tr["passes"]:
        L += ["TRANSFERS. A gross effect measured on the long feed applies to Deriv's prices."]
    else:
        L += [f"DOES NOT TRANSFER (needs {TRANSFER_MIN} at lag 0). Results below describe the long feed only,"
              " not what Deriv would have paid."]
    return "\n".join(L)


# ---------------------------------------------------------------- 2. gotobi split

def gotobi_rows(epoch, close, cal: JapanCalendar, pre: int = GOTOBI_PRE, post: int = GOTOBI_POST,
                max_gap: float = 900.0) -> List[Dict]:
    """One row per Tokyo business day: pre-fix move, post-fix move, reversal, gotobi flag. Bank holidays and
    weekends are skipped (no fix). A window whose start or end price is stale by more than max_gap drops the
    day, as in clock_study, which removes most Mondays: 03:00 JST Monday is before the market reopens."""
    e, c = np.asarray(epoch, float), np.asarray(close, float)
    if len(e) < 3:
        return []
    jst = timezone(timedelta(hours=9))
    d = datetime.fromtimestamp(e[0], jst).date()
    end = datetime.fromtimestamp(e[-1], jst).date()
    rows = []
    while d <= end:
        if cal.is_business_day(d):
            t = datetime(d.year, d.month, d.day, 9, 55, tzinfo=jst).timestamp()
            a = cl.window_return(e, c, t - pre * 60, t, max_gap)
            b = cl.window_return(e, c, t, t + post * 60, max_gap)
            if a is not None and b is not None:
                rows.append({"fix_epoch": t, "date": d, "year": d.year, "pre": a, "post": b,
                             "rev": a - b, "gotobi": cal.is_gotobi(d)})
        d += timedelta(days=1)
    return rows


def gotobi_block(rows: List[Dict]) -> Dict:
    g = [r for r in rows if r["gotobi"]]
    o = [r for r in rows if not r["gotobi"]]
    out = {"n": len(rows), "all": stats([r["rev"] for r in rows]),
           "split": diff_stats([r["rev"] for r in g], [r["rev"] for r in o]),
           "pre_split": diff_stats([r["pre"] for r in g], [r["pre"] for r in o]),
           "g_pre": stats([r["pre"] for r in g])}
    return out


def gotobi_study(epoch, close, cal: JapanCalendar, eras: Sequence[Tuple[int, int]], rt_bps: float,
                 pre: int = GOTOBI_PRE, post: int = GOTOBI_POST, null_seed: int = 71,
                 null: bool = True) -> Dict:
    e, c = np.asarray(epoch, float), np.asarray(close, float)
    rows = gotobi_rows(e, c, cal, pre, post)
    if len(rows) < 60:
        raise ValueError(f"only {len(rows)} usable fix days")
    res = {"rows": rows, "pre": pre, "post": post, "rt_bps": rt_bps, "full": gotobi_block(rows),
           "eras": [], "years": {}}
    years = sorted({r["year"] for r in rows})
    for era in eras:
        sub = [r for r in rows if era[0] <= r["year"] <= era[1]]
        if len(sub) >= 30:
            res["eras"].append((era_label(era, [r["year"] for r in sub]), gotobi_block(sub)))
    for y in years:
        sub = [r for r in rows if r["year"] == y]
        res["years"][y] = {"all": stats([r["rev"] for r in sub]),
                           "g": stats([r["rev"] for r in sub if r["gotobi"]]),
                           "o": stats([r["rev"] for r in sub if not r["gotobi"]])}
    if null:
        nr = cl.random_windows(e, c, max(3 * len(rows), 300), pre, post, "tokyo", seed=null_seed)["rows"]
        res["null"] = stats([r["pre_bps"] - r["post_bps"] for r in nr])
        res["vs_null"] = diff_stats([r["rev"] for r in rows], [r["pre_bps"] - r["post_bps"] for r in nr])
    return res


def _line(label: str, s: Dict, target: float, width: int = 22) -> str:
    if s.get("n", 0) < 2:
        return f"  {label:<{width}} too few days"
    return (f"  {label:<{width}} {s['n']:>5}  {s['mean']:+7.3f} bps  floor {s['floor']:5.2f}  "
            f"t {s['t']:+5.2f}  {resolves(s['floor'], target)}")


def _diff_line(label: str, d: Dict, target: float, width: int = 22) -> str:
    if not d.get("ok"):
        return f"  {label:<{width}} too few days"
    return (f"  {label:<{width}}        {d['diff']:+7.3f} bps  floor {d['floor']:5.2f}  "
            f"t {d['t']:+5.2f}  {resolves(d['floor'], target)}")


def _cost_lines(gross: Dict, trips: int, rt: float, label: str) -> List[str]:
    if gross.get("n", 0) < 2:
        return []
    out = []
    for mult, tag in ((1.0, ""), (STRESS, " at +50% spread")):
        cost = trips * rt * mult
        net = gross["mean"] - cost
        lo = net - gross["floor"]
        out.append(f"  {label}{tag}: {gross['mean']:+.3f} gross - {cost:.3f} cost = {net:+.3f} bps"
                   + ("   POSITIVE beyond the floor" if lo > 0 else ""))
    return out


def format_gotobi(r: Dict, sym: str = "USDJPY", target: float = TARGET_FIX_BPS) -> str:
    rows = r["rows"]
    f = r["full"]
    L = [f"GOTOBI SPLIT  {sym} long feed  {rows[0]['date']} to {rows[-1]['date']}",
         f"{r['pre']}m before the 09:55 JST fix (from 03:00 JST) and {r['post']}m after (to 12:00 JST); "
         "reversal = pre-fix move minus post-fix move",
         f"{f['n']} fix days; Japanese bank holidays and weekends skipped; days with a stale window end dropped",
         f"published effect used to judge the floors: {target} bps (Ito and Yamada, all days)", "",
         "FULL SAMPLE                days     mean           floor        t"]
    L.append(_line("all days, reversal", f["all"], target))
    if "vs_null" in r:
        L.append(_line("random windows", r["null"], target))
        L.append(_diff_line("fix minus random", r["vs_null"], target))
    sp = f["split"]
    if sp.get("ok"):
        L.append(_line("gotobi days", sp["a"], target))
        L.append(_line("other days", sp["b"], target))
        L.append(_diff_line("gotobi minus other", sp, target))
    ps = f["pre_split"]
    if ps.get("ok"):
        L.append(_diff_line("pre leg, g minus o", ps, target))
    L += ["", f"COST  Deriv spread {r['rt_bps']:.3f} bps a round trip"]
    L += _cost_lines(f["all"], 2, r["rt_bps"], "reversal every day (2 round trips)")
    if sp.get("ok"):
        L += _cost_lines(sp["a"], 2, r["rt_bps"], "reversal on gotobi days only")
    L += _cost_lines(f["g_pre"], 1, r["rt_bps"], "long into the fix on gotobi days (1 round trip)")
    L += ["", "BY ERA (Ito and Yamada show fix-time spikes falling from 0.64 a minute in 2008 to 0.12 in 2013)"]
    for label, b in r["eras"]:
        L.append(f" {label}  ({b['n']} days)")
        L.append(_line("all days", b["all"], target))
        if b["split"].get("ok"):
            L.append(_line("gotobi days", b["split"]["a"], target))
            L.append(_diff_line("gotobi minus other", b["split"], target))
            L += _cost_lines(b["split"]["a"], 2, r["rt_bps"], "  gotobi-only reversal")
    L += ["", "year   days   all days    gotobi    other"]
    for y, v in r["years"].items():
        L.append(f"{y}  {v['all']['n']:>5}   {v['all']['mean']:+7.2f}   {v['g']['mean']:+7.2f}   "
                 f"{v['o']['mean']:+7.2f}")
    L += ["", gotobi_verdict(r, target)]
    return "\n".join(L)


def gotobi_verdict(r: Dict, target: float = TARGET_FIX_BPS) -> str:
    sp = r["full"]["split"]
    if not sp.get("ok"):
        return "No verdict: too few gotobi or other days."
    if sp["floor"] >= target:
        need = int(np.ceil(r["full"]["n"] * (sp["floor"] / target) ** 2))
        return (f"UNDERPOWERED. The split resolves only gaps above {sp['floor']:.2f} bps, above the published "
                f"{target}. About {need} fix days would settle it; there are {r['full']['n']}.")
    g = sp["a"]
    net = g["mean"] - 2 * r["rt_bps"]
    if sp["t"] > 1.96 and net - g["floor"] > 0:
        return ("CANDIDATE. Gotobi days beat other days and the gotobi-only reversal clears Deriv's spread "
                "beyond its floor. Check it holds in the latest era, that the transfer check passed, and "
                "count it in the trial ledger before trusting it.")
    if sp["t"] > 1.96:
        return ("REAL BUT SMALLER THAN THE COST. Gotobi days differ from other days, but the gotobi-only "
                "reversal does not clear two round trips of Deriv's spread.")
    return (f"NO EFFECT. The split could resolve {sp['floor']:.2f} bps, below the published {target}, and "
            f"found {sp['diff']:+.2f} (t {sp['t']:+.2f}). This is a measured null, not missing evidence.")


# ---------------------------------------------------------------- 3. gold hour profile

def block_returns(epoch, close, start_h: int, end_h: int, max_gap: float = 900.0) -> List[float]:
    """Daily return from start_h:00 to end_h:00 UTC on weekdays, in bps."""
    e, c = np.asarray(epoch, float), np.asarray(close, float)
    out = []
    d0 = int(e[0] // 86400)
    d1 = int(e[-1] // 86400)
    for day in range(d0, d1 + 1):
        if (day + 3) % 7 >= 5:                         # 1970-01-01 was a Thursday; skip Sat, Sun
            continue
        t0, t1 = day * 86400 + start_h * 3600, day * 86400 + end_h * 3600
        v = cl.window_return(e, c, t0, t1, max_gap)
        if v is not None:
            out.append(v)
    return out


def gold_study(feed: Dict[str, np.ndarray], eras: Sequence[Tuple[int, int]], rt_bps: float,
               east=ss.ASIAN_UTC) -> Dict:
    h = candles.resample(feed, 3600) if candles.granularity(feed) < 3600 else feed
    years = np.array([datetime.fromtimestamp(t, timezone.utc).year for t in h["epoch"]])
    east_h = list(range(east[0], east[1]))
    rest_h = [x for x in range(24) if x not in east_h]
    prof = ss.hour_profile(h["epoch"], h["close"])
    res = {"profile": prof, "pooled": ss.pooled_contrast(prof, east_h, rest_h), "eras": [], "rt_bps": rt_bps,
           "east": east, "span": (float(h["epoch"][0]), float(h["epoch"][-1]))}
    ct = close_times(feed)
    res["block"] = stats(block_returns(ct, feed["close"], east[0], east[1]))
    for era in eras:
        m = (years >= era[0]) & (years <= era[1])
        if m.sum() < 24 * 60:
            continue
        try:
            p = ss.hour_profile(h["epoch"][m], h["close"][m])
        except ValueError:
            continue
        fm = (feed["epoch"] >= h["epoch"][m][0]) & (feed["epoch"] <= h["epoch"][m][-1] + 3600)
        res["eras"].append((era_label(era, years[m].tolist()), ss.pooled_contrast(p, east_h, rest_h),
                            stats(block_returns(ct[fm], feed["close"][fm], east[0], east[1]))))
    return res


def format_gold(r: Dict, sym: str = "XAUUSD", target: float = TARGET_GOLD_BPS_HOUR) -> str:
    lo, hi = r["span"]
    e0, e1 = r["east"]
    L = [f"GOLD HOUR OF DAY  {sym} long feed  {_day(lo)} to {_day(hi)}",
         f"published shape used to judge the floor: about {target} bps per eastern hour (Donati and Jung)", ""]
    L.append(ss.format_profile(r["profile"], sym + " long feed"))
    L += ["", f"POOLED CONTRAST  an eastern hour ({e0:02d}:00-{e1:02d}:00 UTC) against any other hour, "
          "bps per hour"]

    def pooled(label, p):
        if not p.get("ok"):
            return f"  {label:<14} too few observations"
        return (f"  {label:<14} east {p['a_bps']:+7.3f}  rest {p['b_bps']:+7.3f}  difference "
                f"{p['diff_bps']:+7.3f}  floor {p['detectable_bps']:5.2f}  t {p['t']:+5.2f}  "
                f"{resolves(p['detectable_bps'], target)}")
    L.append(pooled("full sample", r["pooled"]))
    for label, p, _ in r["eras"]:
        L.append(pooled(label, p))
    L += ["", f"EAST BLOCK TRADE  long {e0:02d}:00 to {e1:02d}:00 UTC every weekday, Deriv spread "
          f"{r['rt_bps']:.3f} bps a round trip"]
    L.append(_line("full sample", r["block"], target * (e1 - e0), width=14))
    L += _cost_lines(r["block"], 1, r["rt_bps"], "full sample")
    for label, _, b in r["eras"]:
        L.append(_line(label, b, target * (e1 - e0), width=14))
        L += _cost_lines(b, 1, r["rt_bps"], label)
    L += ["", gold_verdict(r, target)]
    return "\n".join(L)


def gold_verdict(r: Dict, target: float = TARGET_GOLD_BPS_HOUR) -> str:
    p = r["pooled"]
    if not p.get("ok"):
        return "No verdict: too few observations."
    if p["detectable_bps"] >= target:
        return (f"UNDERPOWERED. The pooled contrast resolves only {p['detectable_bps']:.2f} bps/hour, above the "
                f"published {target}.")
    b = r["block"]
    net = b["mean"] - r["rt_bps"]
    if p["t"] > 1.96 and net - b["floor"] > 0:
        return ("CANDIDATE. Eastern hours beat the rest and the daily east-block trade clears Deriv's spread "
                "beyond its floor. Check the latest era and the transfer check before trusting it.")
    if abs(p["t"]) > 1.96:
        return ("A SHAPE, BUT NOT A TRADE. Eastern hours differ from the rest, but the daily block trade does "
                "not clear Deriv's spread beyond its floor.")
    return (f"NO SHAPE. The pooled contrast could resolve {p['detectable_bps']:.2f} bps/hour, below the published "
            f"{target}, and found {p['diff_bps']:+.2f} (t {p['t']:+.2f}). A measured null.")


# ---------------------------------------------------------------- main

def parse_spreads(items: Sequence[str]) -> Dict[str, float]:
    out = {}
    for it in items or []:
        k, _, v = it.partition("=")
        if not v:
            raise SystemExit(f"--spread wants SYMBOL=bps, got {it!r}")
        out[k.strip().upper()] = float(v)
    return out


def save_gotobi_rows(rows: List[Dict], cache_dir: Optional[str] = None) -> str:
    cache_dir = cache_dir or DATA_DIR
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, "long_feed_gotobi_days.csv")
    with open(path, "w") as f:
        f.write("date,gotobi,pre_bps,post_bps,reversal_bps\n")
        for r in rows:
            f.write(f"{r['date']},{int(r['gotobi'])},{r['pre']:.4f},{r['post']:.4f},{r['rev']:.4f}\n")
    return path


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--feed-dir", default=FEED_DIR, help="folder of HistData ZIPs (default data/histdata)")
    ap.add_argument("--inventory", action="store_true", help="list files, coverage and missing years, then stop")
    ap.add_argument("--only", choices=("transfer", "gotobi", "gold"), help="run one part")
    ap.add_argument("--no-deriv", action="store_true", help="skip the Deriv fetch and the transfer check")
    ap.add_argument("--deriv-pages", type=int, default=8, help="pages of 5000 Deriv 15-minute candles")
    ap.add_argument("--spread", action="append", metavar="SYMBOL=BPS",
                    help="Deriv's quoted spread in bps, e.g. --spread USDJPY=0.9 --spread XAUUSD=1.2")
    ap.add_argument("--eras", default=DEFAULT_ERAS, help="comma list of year ranges")
    ap.add_argument("--start", type=int, default=2000, help="first year to use")
    a = ap.parse_args(argv)

    if a.inventory:
        print(inventory(a.feed_dir))
        return
    from analysis_checker import trials
    eras = parse_eras(a.eras)
    overrides = parse_spreads(a.spread)
    cal = JapanCalendar()
    want = {"transfer": ["USDJPY", "XAUUSD"], "gotobi": ["USDJPY"], "gold": ["XAUUSD"]}
    syms = want[a.only] if a.only else ["USDJPY", "XAUUSD"]
    feeds, derivs = {}, {}
    for s in syms:
        print(f"{s}: loading the long feed from {a.feed_dir} ...", flush=True)
        try:
            d = load_feed(s, a.feed_dir, verbose=True)
        except (FileNotFoundError, ValueError) as e:
            print(f"  {e}\n")
            continue
        m = d["epoch"] >= datetime(a.start, 1, 1, tzinfo=timezone.utc).timestamp()
        feeds[s] = {k: v[m] for k, v in d.items()}
        print(f"  {m.sum():,} bars, {_day(feeds[s]['epoch'][0])} to {_day(feeds[s]['epoch'][-1])}", flush=True)
    if not feeds:
        print("Nothing loaded. Run with --inventory to see what to download.")
        return
    run_transfer = not a.no_deriv and a.only in (None, "transfer")
    if run_transfer:
        from analysis_checker import walk_forward as wf
        for s in feeds:
            ds = SYMBOLS[s]["deriv"]
            print(f"{ds}: loading Deriv 900s candles ...", flush=True)
            try:
                derivs[s] = wf.load_bars(ds, 900, a.deriv_pages)
            except Exception as e:                     # noqa: BLE001
                print(f"  skipped: {str(e)[:110]}")
    print()
    if run_transfer:
        for s, f in feeds.items():
            if s not in derivs:
                print(f"TRANSFER CHECK  {s}: not run, no Deriv candles.\n")
                continue
            tr = transfer_check(f, derivs[s])
            wa = window_agreement(f, derivs[s], cal) if s == "USDJPY" else None
            print(format_transfer(s, SYMBOLS[s]["deriv"], tr, wa))
            print()
    n_trials = 0
    if a.only in (None, "gotobi") and "USDJPY" in feeds:
        f = feeds["USDJPY"]
        price = recent_price(derivs["USDJPY"]) if "USDJPY" in derivs else recent_price(f)
        rt, src = spread_bps("USDJPY", price, overrides)
        print(f"USDJPY spread {rt:.3f} bps ({src})")
        try:
            r = gotobi_study(close_times(f), f["close"], cal, eras, rt)
            print()
            print(format_gotobi(r))
            print(f"\nDays saved to {save_gotobi_rows(r['rows'])}")
            n = 2 + len(r["eras"])                     # all-days vs random, the full split, one per era
            trials.record("long feed gotobi USDJPY", n)
            n_trials += n
        except ValueError as e:
            print(f"  gotobi: {e}")
        print()
    if a.only in (None, "gold") and "XAUUSD" in feeds:
        f = feeds["XAUUSD"]
        price = recent_price(derivs["XAUUSD"]) if "XAUUSD" in derivs else recent_price(f)
        rt, src = spread_bps("XAUUSD", price, overrides)
        print(f"XAUUSD spread {rt:.3f} bps ({src})")
        try:
            r = gold_study(f, eras, rt)
            print()
            print(format_gold(r))
            n = 1 + len(r["eras"])
            trials.record("long feed gold hours XAUUSD", n)
            n_trials += n
        except ValueError as e:
            print(f"  gold: {e}")
        print()
    if n_trials:
        print(f"{n_trials} tests recorded in the trial ledger.")
    print(trials.line())


if __name__ == "__main__":
    main()
