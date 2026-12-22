#!/usr/bin/env python3
"""
Bridge between the TIMI signal bot and the checker.

The bot's signals carry no indicator conditions, only: symbol, action, confidence, stop and target as a
percent of entry, and a hold time in minutes. So the bridge tests exactly that:

  replay   takes the bot's PAST signals (export of the mt5_signals table as CSV), plays each one on
           1 minute Deriv candles with its own stop, target and hold time, and compares the result with
           random entries that use the same stop, target and hold time. Result is saved per symbol and side.
  text     takes ONE new signal (the Telegram message text) and reports what its stop, target and hold
           time can do after costs on random entries, plus the saved record of that symbol and side.

  python3 research/analysis_checker/signal_bridge.py replay signals.csv
  python3 research/analysis_checker/signal_bridge.py text "TIMI SIGNAL ... "

A symbol and side is CLEARED only when ALL are true: at least 100 replayed signals, positive average after
costs, beats the random entries (p at most 0.05 after the Benjamini-Yekutieli correction for the number of
groups tested), and profit in at least 2 of 3 time thirds. Everything else is NOT CLEARED. Cleared means "worth small live
testing", not a promise.
"""
import asyncio
import csv
import json
import math
import os
import re
import sys
import time
from typing import Dict, List, Optional

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import candles, deriv_history, engine, risk_sim, trials  # noqa: E402
from analysis_checker.parser import COST_PIPS  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
STATUS_PATH = os.path.join(DATA_DIR, "replay_status.json")
MIN_SIGNALS = 100
P_CLEAR = 0.05
N_SIMS = 4000
MAX_HOLD = 1440
BARS_PER_PAGE = 1400          # a page of 1 minute candles is at least this many bars
DEFAULT_COST_BPS = 2.0        # round trip, for symbols with no listed spread

MT5_TO_DERIV = {
    "EURUSD": "frxEURUSD", "GBPUSD": "frxGBPUSD", "USDJPY": "frxUSDJPY", "AUDUSD": "frxAUDUSD",
    "USDCAD": "frxUSDCAD", "USDCHF": "frxUSDCHF", "EURGBP": "frxEURGBP", "EURJPY": "frxEURJPY",
    "GBPJPY": "frxGBPJPY", "NZDUSD": "frxNZDUSD", "AUDJPY": "frxAUDJPY", "XAUUSD": "frxXAUUSD",
    "XAGUSD": "frxXAGUSD", "BTCUSD": "cryBTCUSD", "ETHUSD": "cryETHUSD",
    "Boom 1000 Index": "BOOM1000", "Boom 500 Index": "BOOM500",
    "Crash 1000 Index": "CRASH1000", "Crash 500 Index": "CRASH500",
    "Volatility 10 Index": "R_10", "Volatility 25 Index": "R_25", "Volatility 50 Index": "R_50",
    "Volatility 75 Index": "R_75", "Volatility 100 Index": "R_100",
    "Jump 10 Index": "JD10", "Jump 25 Index": "JD25", "Jump 50 Index": "JD50",
    "Jump 75 Index": "JD75", "Jump 100 Index": "JD100",
}


def to_deriv(symbol: str) -> str:
    s = symbol.strip()
    if s in MT5_TO_DERIV:
        return MT5_TO_DERIV[s]
    return s


def cost_fraction(deriv_symbol: str, ref_price: float) -> float:
    """Round trip spread as a fraction of price."""
    if deriv_symbol.startswith("frx"):
        pair = deriv_symbol[3:]
        pips = COST_PIPS.get(pair, 2.0)
        pip = 0.1 if pair.startswith("XAU") else (0.01 if (pair.startswith("XAG") or "JPY" in pair) else 0.0001)
        return pips * pip / ref_price
    return DEFAULT_COST_BPS / 1e4


# ---------------------------------------------------------------- parsing

def parse_signal_text(text: str) -> Optional[Dict]:
    """Reads the bot's Telegram signal. Returns None when it is not a TIMI signal with a stop and target."""
    if "TIMI SIGNAL" not in text.upper():
        return None

    def grab(pat):
        m = re.search(pat, text, re.I)
        return m.group(1) if m else None
    sym, act = grab(r"Symbol:\s*(\S+)"), grab(r"Action:\s*(BUY|SELL)")
    sl, tp = grab(r"SL:[^|\n]*\|\s*-?([\d.]+)\s*%"), grab(r"TP:[^|\n]*\|\s*\+?([\d.]+)\s*%")
    hold = grab(r"Hold:\s*(\d+)")
    if not (sym and act and sl and tp and hold):
        return None
    return {"symbol": sym, "side": 1 if act.upper() == "BUY" else -1, "sl_pct": float(sl) / 100,
            "tp_pct": float(tp) / 100, "hold": int(hold), "confidence": grab(r"Confidence:\s*([\d.]+)"),
            "entry": grab(r"Entry:\s*([\d.]+)"), "monitor_only": "Monitor Only" in text}


_ALIAS = {"created_at": ("created_at", "time", "ts", "timestamp"), "symbol": ("symbol",),
          "action": ("action", "side"), "sl_pct": ("sl_pct", "slpct"), "tp_pct": ("tp_pct", "tppct"),
          "hold": ("optimal_hold_mins", "hold_mins", "hold")}


def load_signals_csv(path: str) -> List[Dict]:
    """mt5_signals export. Needs created_at, symbol, action, sl_pct, tp_pct and optimal_hold_mins."""
    import datetime
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        rd = csv.DictReader(f)
        cols = {c.strip().lower(): c for c in (rd.fieldnames or [])}
        pick = {}
        for k, names in _ALIAS.items():
            for n in names:
                if n in cols:
                    pick[k] = cols[n]
                    break
        missing = [k for k in _ALIAS if k not in pick]
        if missing:
            raise ValueError("CSV is missing columns: " + ", ".join(missing))
        for r in rows_iter(rd):
            try:
                ts = r[pick["created_at"]].strip().replace("Z", "+00:00")
                dt = datetime.datetime.fromisoformat(ts)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.timezone.utc)
                sl, tp = _opt_float(r[pick["sl_pct"]]), _opt_float(r[pick["tp_pct"]])
                act = r[pick["action"]].strip().upper()
                if act not in ("BUY", "SELL") or (sl is not None and sl <= 0) or (tp is not None and tp <= 0):
                    continue
                if sl is None or tp is None:       # no stop or target recorded: judge the direction over the hold time
                    sl = tp = None
                rows.append({"epoch": dt.timestamp(), "symbol": r[pick["symbol"]].strip(),
                             "side": 1 if act == "BUY" else -1, "sl_pct": sl, "tp_pct": tp,
                             "hold": max(1, min(MAX_HOLD, int(float(r[pick["hold"]] or 5))))})
            except Exception:
                continue
    given = [r["sl_pct"] for r in rows if r["sl_pct"] is not None]
    if given and float(np.median(given)) > 0.03:   # file stores percent, the bot stores fractions
        for r in rows:
            if r["sl_pct"] is not None:
                r["sl_pct"], r["tp_pct"] = r["sl_pct"] / 100, r["tp_pct"] / 100
    rows.sort(key=lambda x: x["epoch"])
    return rows


def _opt_float(v):
    v = (v or "").strip().lower()
    if v in ("", "null", "none", "nan"):
        return None
    return float(v)


def rows_iter(rd):
    for r in rd:
        yield r


# ---------------------------------------------------------------- candles

def minute_candles(deriv_symbol: str, pages: int, cache_dir: str = DATA_DIR, fetcher=None, max_age: int = 900):
    """1 minute candles, cached on disk. Returns (arrays, note)."""
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, f"{deriv_symbol}_1M.csv")
    have = os.path.exists(path)
    if have and time.time() - os.path.getmtime(path) < max_age:
        return candles.load_ohlc_csv(path), ""
    try:
        fetcher = fetcher or (lambda s, p: deriv_history.to_arrays(
            asyncio.run(deriv_history._fetch_async(s, 60, p))))
        d = fetcher(deriv_symbol, pages)
        if len(d["close"]) < 300:
            raise RuntimeError(f"only {len(d['close'])} candles came back")
        candles.save_ohlc_csv(path, d)
        return d, ""
    except Exception as e:
        if have:
            return candles.load_ohlc_csv(path), f"Could not refresh candles ({e}); used the saved copy."
        raise


# ---------------------------------------------------------------- statistics

def _stop_d(sl_pct, price: float) -> float:
    """Distance in price. None means no stop: a distance that is never reached."""
    return 1e9 * price if sl_pct is None else sl_pct * price


def _tp_d(tp_pct, price: float) -> float:
    return 0.0 if tp_pct is None else tp_pct * price     # 0 means no target


def random_pool(d, side: int, sl_pct: float, tp_pct: float, hold: int, cost_frac: float,
                max_starts: int = 30000, seed: int = 11) -> Dict[str, np.ndarray]:
    """Net result (as a fraction of entry) of random entries with the given stop, target and hold."""
    n = len(d["close"])
    last = n - 2 - hold
    if last < 100:
        raise ValueError("not enough candles for this hold time")
    rng = np.random.default_rng(seed)
    starts = np.arange(0, last)
    if len(starts) > max_starts:
        starts = np.sort(rng.choice(starts, max_starts, replace=False))
    ref = float(np.mean(d["close"]))
    r = engine.simulate(d, starts, side, _stop_d(sl_pct, ref), _tp_d(tp_pct, ref), hold, cost_frac * ref)
    return {"net": r["net"] / r["entry"], "kind": r["kind"], "gross": r["gross"] / r["entry"]}


def play_signals(d, sigs: List[Dict], cost_fn) -> Dict[str, np.ndarray]:
    """Plays each signal on its own candles. Skips signals the candle history does not cover."""
    ep = d["epoch"]
    nets, kinds, times = [], [], []
    for s in sigs:
        i = int(np.searchsorted(ep, s["epoch"], side="right")) - 1
        k = s["hold"]
        if i < 0 or ep[0] > s["epoch"] or i + 1 + k >= len(ep):
            continue
        entry = float(d["open"][i + 1])
        r = engine.simulate(d, np.array([i]), s["side"], _stop_d(s["sl_pct"], entry),
                            _tp_d(s["tp_pct"], entry), k, cost_fn(entry) * entry)
        nets.append(float(r["net"][0] / entry))
        kinds.append(int(r["kind"][0]))
        times.append(s["epoch"])
    return {"net": np.array(nets), "kind": np.array(kinds, int), "epoch": np.array(times)}


def p_vs_random(obs: np.ndarray, pool: np.ndarray, n_sims: int = N_SIMS, seed: int = 5) -> float:
    """Chance that n random entries average at least as well as the signals did."""
    n = len(obs)
    if n == 0 or len(pool) == 0:
        return 1.0
    rng = np.random.default_rng(seed)
    means = pool[rng.integers(0, len(pool), size=(n_sims, n))].mean(1)
    return float((np.sum(means >= obs.mean()) + 1) / (n_sims + 1))


def thirds(net: np.ndarray, epoch: np.ndarray) -> List[float]:
    if len(net) < 3:
        return []
    o = np.argsort(epoch)
    return [float(x.mean()) for x in np.array_split(net[o], 3)]


def benjamini_hochberg(ps: List[float], q: float = 0.10) -> List[bool]:
    m = len(ps)
    order = sorted(range(m), key=lambda i: ps[i])
    cut = -1
    for rank, i in enumerate(order, 1):
        if ps[i] <= q * rank / m:
            cut = rank
    out = [False] * m
    for rank, i in enumerate(order, 1):
        if rank <= cut:
            out[i] = True
    return out


def benjamini_yekutieli(ps: List[float], q: float = 0.10, extra_m: int = 0) -> List[bool]:
    """False discovery control that stays valid when the tests are correlated (nearby holds, delays, symbols).
    Stricter than benjamini_hochberg by the factor 1 + 1/2 + ... + 1/m. extra_m adds that many untested-or-failed
    earlier trials to m, which is the way to charge a result for everything tried before it."""
    m = len(ps) + max(0, extra_m)
    if not ps:
        return []
    c = sum(1.0 / i for i in range(1, m + 1))
    order = sorted(range(len(ps)), key=lambda i: ps[i])
    cut = -1
    for rank, i in enumerate(order, 1):
        if ps[i] <= q * rank / (m * c):
            cut = rank
    out = [False] * len(ps)
    for rank, i in enumerate(order, 1):
        if rank <= cut:
            out[i] = True
    return out


def group_verdict(n: int, mean: float, p: float, parts: List[float], bh_ok: bool) -> str:
    if n < MIN_SIGNALS:
        return "TOO FEW SIGNALS"
    if mean <= 0:
        return "NOT PROFITABLE"
    stable = sum(1 for x in parts if x > 0) >= 2
    if p <= P_CLEAR and bh_ok and stable:
        return "CLEARED"
    if p <= 0.25:
        return "PROMISING, NOT CONFIRMED"
    return "NO BETTER THAN CHANCE"


# ---------------------------------------------------------------- replay

def replay(rows: List[Dict], pages_cap: int = 300, fetcher=None, cache_dir: str = DATA_DIR,
           progress=print) -> Dict:
    """Groups signals by symbol and side, replays each group, returns the results."""
    by_sym: Dict[str, List[Dict]] = {}
    for r in rows:
        by_sym.setdefault(to_deriv(r["symbol"]), []).append(r)
    results, notes = [], []
    now = time.time()
    for sym, sigs in sorted(by_sym.items()):
        span_min = (now - sigs[0]["epoch"]) / 60
        pages = int(min(pages_cap, max(2, math.ceil(span_min * (5 / 7 if sym.startswith("frx") else 1) / BARS_PER_PAGE) + 1)))
        progress(f"{sym}: downloading up to {pages} pages of 1 minute candles ({len(sigs)} signals)")
        deriv_history.PROGRESS_NOTE = lambda m, sym=sym: progress(f"    {sym}: {m}")
        deriv_history.PROGRESS = lambda n, pg, sym=sym: progress(f"    {sym}: page {pg}, {n} candles") if pg % 10 == 0 else None
        try:
            d, note = minute_candles(sym, pages, cache_dir, fetcher, max_age=7 * 86400)
        except Exception as e:
            notes.append(f"{sym}: no candles ({e})")
            continue
        if note:
            notes.append(f"{sym}: {note}")
        covered_from = float(d["epoch"][0])
        for side, has_stop in ((1, True), (1, False), (-1, True), (-1, False)):
            g_all = [s for s in sigs if s["side"] == side and (s["sl_pct"] is not None) == has_stop]
            g, last_end = [], -1.0
            for s in g_all:                    # one trade at a time: skip signals fired inside the previous one's hold time
                if s["epoch"] >= last_end:
                    g.append(s)
                    last_end = s["epoch"] + s["hold"] * 60
            dropped = len(g_all) - len(g)
            if not g:
                continue
            played = play_signals(d, g, lambda px, sym=sym: cost_fraction(sym, px))
            n = len(played["net"])
            skipped = len(g) - n
            if n == 0:
                notes.append(f"{sym} {'BUY' if side > 0 else 'SELL'}: none of {len(g)} signals fall inside the candle history "
                             f"(history starts {time.strftime('%Y-%m-%d', time.gmtime(covered_from))}).")
                continue
            # random entries use the median geometry of the group
            if any(s["sl_pct"] is None for s in g):
                sl = tp = None
            else:
                sl, tp = float(np.median([s["sl_pct"] for s in g])), float(np.median([s["tp_pct"] for s in g]))
            hold = int(np.median([s["hold"] for s in g]))
            try:
                pool = random_pool(d, side, sl, tp, hold, cost_fraction(sym, float(np.mean(d["close"]))))
                p = p_vs_random(played["net"], pool["net"])
                rand_mean = float(pool["net"].mean())
            except ValueError:
                p, rand_mean = 1.0, float("nan")
            results.append({"symbol": sym, "side": "BUY" if side > 0 else "SELL", "mode": "stop" if has_stop else "hold",
                            "n": n, "skipped": skipped,
                            "dropped_overlap": dropped,
                            "win": float((played["net"] > 0).mean()),
                            "exp_bps": float(played["net"].mean() * 1e4),
                            "rand_bps": rand_mean * 1e4, "p": p,
                            "thirds_bps": [x * 1e4 for x in thirds(played["net"], played["epoch"])],
                            "kinds": [float((played["kind"] == k).mean()) for k in (1, 0, 2)],
                            "sl_pct": sl, "tp_pct": tp, "hold": hold,
                            "net_bps": [round(float(v) * 1e4, 2) for v in played["net"]]})
            progress(f"  {sym} {results[-1]['side']}: {n} signals replayed")
    big = [r for r in results if r["n"] >= MIN_SIGNALS]       # only groups big enough to judge count toward the correction
    flags = dict(zip(map(id, big), benjamini_yekutieli([r["p"] for r in big]))) if big else {}
    trials.record("signal replay groups", len(big))
    for r in results:
        r["bh"] = flags.get(id(r), False)
        r["verdict"] = group_verdict(r["n"], r["exp_bps"], r["p"], r["thirds_bps"], r["bh"])
    results.sort(key=lambda r: r["p"])
    return {"made": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()), "groups": results, "notes": notes}


def save_status(res: Dict, path: str = STATUS_PATH) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(res, f, indent=1)


def load_status(path: str = STATUS_PATH) -> Optional[Dict]:
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


def format_replay(res: Dict) -> str:
    g = res["groups"]
    lines = [f"SIGNAL REPLAY ({res['made']})", f"{len(g)} symbol/side groups tested", ""]
    cleared = [x for x in g if x["verdict"] == "CLEARED"]
    lines.append(f"CLEARED: {len(cleared)}   (the rest are NOT CLEARED)")
    lines.append("")
    lines.append("symbol      side  signals  win%  exp bps  random bps  p      verdict")
    for x in g:
        lines.append(f"{x['symbol'] + ('*' if x.get('mode') == 'hold' else ''):<12}{x['side']:<5}{x['n']:>7}  {x['win']*100:4.0f}  {x['exp_bps']:7.1f}  "
                     f"{x['rand_bps']:9.1f}  {x['p']:.3f}  {x['verdict']}")
    if any(x.get("mode") == "hold" for x in g):
        lines += ["", "* = no stop or target was recorded for these signals: judged hold-only (enter at the signal, exit after the hold time)."]
    lines += ["", "bps = hundredths of a percent per trade after spread. 'random bps' is what random entries with the",
              "same stop, target and hold would average. A group is CLEARED only with 100 or more signals, a positive",
              "average, p at most 0.05 after the Benjamini-Yekutieli correction for the number of groups, and profit in 2 of 3 time thirds."]
    lines += _risk_lines(g)
    lines += ["", trials.line()]
    if res["notes"]:
        lines += ["", "Notes:"] + ["- " + n for n in res["notes"]]
    return "\n".join(lines)


def _risk_lines(groups: List[Dict], leverage: float = 10.0, top: int = 8) -> List[str]:
    """Trade-order shuffle for the biggest groups at one leverage. Skipped for old saved results without trade returns."""
    rows = []
    for x in sorted((x for x in groups if x.get("net_bps") and len(x["net_bps"]) >= MIN_SIGNALS), key=lambda x: -x["n"])[:top]:
        net = np.array(x["net_bps"]) / 1e4
        r = risk_sim.simulate(net, leverage, trades=500, sims=1000)
        rows.append(f"{x['symbol'] + ('*' if x.get('mode') == 'hold' else ''):<12}{x['side']:<5}{x['n']:>7}  {r['median_final']:>8.2f}x  "
                    f"{r['dd95'] * 100:>9.0f}%  {r['p_ruin'] * 100:>9.1f}%  {risk_sim.kelly_leverage(net):>8.1f}x")
    if not rows:
        return []
    return ["", f"RISK AT {leverage:.0f}x LEVERAGE (same trades, order reshuffled, 500 trades, ruin = lose half from the peak)",
            "symbol      side  signals  median end  bad drawdown  ruin chance  Kelly lev"] + rows + \
           ["Kelly lev of 0.0x means the average trade is not positive: no leverage is safe, and the safe bet is nothing."]


# ---------------------------------------------------------------- one live signal

def check_signal(sig: Dict, d=None, status: Optional[Dict] = None, pages: int = 6, fetcher=None) -> str:
    sym = to_deriv(sig["symbol"])
    side_word = "BUY" if sig["side"] > 0 else "SELL"
    note = ""
    if d is None:
        d, note = minute_candles(sym, pages, fetcher=fetcher)
    px = float(np.mean(d["close"]))
    cf = cost_fraction(sym, px)
    pool = random_pool(d, sig["side"], sig["sl_pct"], sig["tp_pct"], min(MAX_HOLD, sig["hold"]), cf)
    k_t, k_s, k_h = (float((pool["kind"] == k).mean()) for k in (1, 0, 2))
    rr = sig["tp_pct"] / sig["sl_pct"]
    breakeven = (1 + cf / sig["sl_pct"]) / (1 + rr)       # win rate needed if every trade ends at stop or target
    lines = [f"SIGNAL CHECK  {sym} {side_word}  hold {sig['hold']} min",
             f"stop {sig['sl_pct']*100:.2f}%  target {sig['tp_pct']*100:.2f}%  (reward to risk 1:{rr:.1f})",
             f"spread cost {cf*1e4:.1f} bps round trip = {cf/sig['sl_pct']*100:.0f}% of the stop distance", ""]
    lines += ["What this stop, target and hold do on random entries (recent candles):",
              f"  target hit {k_t*100:.0f}%   stop hit {k_s*100:.0f}%   neither (time limit) {k_h*100:.0f}%",
              f"  average {pool['net'].mean()*1e4:+.1f} bps per trade after costs",
              f"  win rate needed to break even, if trades end at stop or target: {breakeven*100:.0f}%", ""]
    if k_h > 0.6:
        lines += ["  Most random trades end on the time limit, so the stop and target barely matter for this signal.", ""]
    rec = None
    if status:
        for x in status.get("groups", []):
            if x["symbol"] == sym and x["side"] == side_word and (rec is None or x.get("mode") == "stop"):
                rec = x
    if rec:
        lines += [f"Saved record of this bot's {sym} {side_word} signals ({status['made']}):",
                  f"  {rec['n']} signals, win {rec['win']*100:.0f}%, {rec['exp_bps']:+.1f} bps per trade, "
                  f"random entries {rec['rand_bps']:+.1f}, p {rec['p']:.3f}",
                  f"  VERDICT: {'CLEARED' if rec['verdict'] == 'CLEARED' else 'NOT CLEARED'} ({rec['verdict']})"]
    else:
        lines += ["No saved record for this symbol and side. Run the replay on the mt5_signals export first.",
                  "  VERDICT: NOT CLEARED (no record)"]
    lines += ["", "This tests the past. It does not know why the bot fired this signal."]
    if sig.get("monitor_only"):
        lines.append("The bot marked this signal Monitor Only (not sent to the EA).")
    if note:
        lines += ["", "Note: " + note]
    return "\n".join(lines)


def check_message(text: str, pages: int = 6) -> Optional[str]:
    """For the Telegram bot: a reply if the text is a TIMI signal, else None."""
    sig = parse_signal_text(text)
    if sig is None:
        return None
    return check_signal(sig, status=load_status(), pages=pages)


def main(argv=None) -> None:
    a = list(sys.argv[1:] if argv is None else argv)
    if len(a) < 2 or a[0] not in ("replay", "text"):
        sys.exit(__doc__)
    if a[0] == "replay":
        rows = load_signals_csv(a[1])
        if not rows:
            sys.exit("No usable signals in that CSV.")
        print(f"{len(rows)} signals from {len({to_deriv(r['symbol']) for r in rows})} symbols. Downloading candles...")
        res = replay(rows, pages_cap=int(os.environ.get("TIMI_MAX_PAGES", "300")),
                     progress=lambda m: print(m, flush=True))
        save_status(res)
        print(format_replay(res))
    else:
        out = check_message(" ".join(a[1:]))
        print(out or "That text is not a TIMI signal with symbol, action, SL, TP and hold.")


if __name__ == "__main__":
    main()
