#!/usr/bin/env python3
"""
Walk-forward test of a family of simple rules, with the SELECTION step inside the test.

A backtest that tries many rules and reports the best one is guaranteed to look good. This does what a trader
would actually do: at each step, pick the best rule on the past only, trade it on the next stretch it has never
seen, then move on. Only those unseen stretches are scored.

The honest comparison is then made on surrogate price paths: the same bar returns shuffled into a random order, which keeps
the average drift and the size of the moves but destroys any trend or reversal. The same pick-the-best-then-trade
procedure runs on each of them. If the real result is not clearly better than what the procedure earns on shuffled
prices, the rules found nothing.

  python3 research/analysis_checker/walk_forward.py                       # hourly bars, default symbols
  python3 research/analysis_checker/walk_forward.py --symbols frxEURUSD,frxXAUUSD --gran 86400 --pages 3

Rules (38): time-series momentum and its opposite, breakout of an n-bar range and its opposite, moving-average crossover and
its opposite, mean reversion to a moving average, and "always long" / "always short". A bar's position is decided at its
close and earns the NEXT bar, so nothing looks ahead. Every change of position pays half the round-trip spread.

R_50 and R_100 are included as CONTROLS: Deriv builds them as random walks, so nothing real can be found in them. If the
test "finds" an edge in a control, the test is broken, not the market.

A symbol is CLEARED only when ALL are true: at least 500 unseen bars, positive average after cost, p at most 0.05 against
the surrogate paths after the Benjamini-Yekutieli correction across the symbols tested, profit in 2 of 3 time thirds of
the unseen bars, and still positive at double the spread. Power: with about 8000 unseen bars a typical forex bar moves 6 to 8 bps, so only an edge of roughly 0.2 bps per bar or more can be
told apart from luck. A weaker edge would be missed, and would not pay the spread anyway. Settings are fixed before looking at results:
changing them after a run counts as new trials.
"""
import argparse
import os
import sys
import time
from typing import Dict, List, Optional, Tuple

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import candles, deriv_history, signal_bridge, trials  # noqa: E402

DATA_DIR = deriv_history.CACHE_DIR
DEFAULT_SYMBOLS = ["frxEURUSD", "frxGBPUSD", "frxUSDJPY", "frxAUDUSD", "frxUSDCAD", "frxUSDCHF", "frxXAUUSD", "frxXAGUSD"]
CONTROLS = ["R_50", "R_100"]
MIN_OOS = 500
P_CLEAR = 0.05
MAX_BARS = 12000
EMBARGO = 5
MOM_LB = (5, 10, 20, 40, 80, 160)
BRK_N = (10, 20, 40, 80, 160)
CROSS = ((5, 20), (10, 50), (20, 100), (50, 200))
MR = ((10, 1.0), (10, 2.0), (20, 1.0), (20, 2.0), (50, 1.0), (50, 2.0))


# ---------------------------------------------------------------- rules

def _roll_mean(c: np.ndarray, w: int) -> np.ndarray:
    cs = np.cumsum(np.concatenate([[0.0], c]))
    out = np.full(len(c), np.nan)
    out[w - 1:] = (cs[w:] - cs[:-w]) / w
    return out


def _roll_std(c: np.ndarray, w: int) -> np.ndarray:
    cs, cs2 = np.cumsum(np.concatenate([[0.0], c])), np.cumsum(np.concatenate([[0.0], c * c]))
    out = np.full(len(c), np.nan)
    m = (cs[w:] - cs[:-w]) / w
    out[w - 1:] = np.sqrt(np.maximum((cs2[w:] - cs2[:-w]) / w - m * m, 0.0))
    return out


def _prev_extreme(c: np.ndarray, n: int, fn) -> np.ndarray:
    out = np.full(len(c), np.nan)
    if len(c) > n:
        win = np.lib.stride_tricks.sliding_window_view(c, n)
        out[n:] = fn(win, axis=1)[:len(c) - n]
    return out


def _ffill_state(sig: np.ndarray) -> np.ndarray:
    idx = np.where(sig != 0, np.arange(len(sig)), 0)
    idx = np.maximum.accumulate(idx)
    return sig[idx]


def rule_names() -> List[str]:
    names = []
    for s in ("", "-"):
        names += [f"{s}mom{L}" for L in MOM_LB]
    for s in ("", "-"):
        names += [f"{s}brk{n}" for n in BRK_N]
    for s in ("", "-"):
        names += [f"{s}ma{f}x{sl}" for f, sl in CROSS]
    names += [f"mr{L}z{int(z)}" for L, z in MR]
    return names + ["long", "short"]


def positions(c: np.ndarray) -> np.ndarray:
    """Rule x bar matrix of positions (-1, 0, 1) decided at each bar's close from data up to that close."""
    n = len(c)
    x = c / c[0]
    rows = []
    for sgn in (1, -1):
        for L in MOM_LB:
            p = np.zeros(n)
            p[L:] = np.sign(x[L:] / x[:-L] - 1.0)
            rows.append(sgn * p)
    for sgn in (1, -1):
        for N in BRK_N:
            hi, lo = _prev_extreme(x, N, np.max), _prev_extreme(x, N, np.min)
            with np.errstate(invalid="ignore"):
                sig = np.where(x > hi, 1, np.where(x < lo, -1, 0)).astype(float)
            rows.append(sgn * _ffill_state(sig))
    for sgn in (1, -1):
        for f, s in CROSS:
            mf, ms = _roll_mean(x, f), _roll_mean(x, s)
            with np.errstate(invalid="ignore"):
                p = np.sign(mf - ms)
            rows.append(sgn * np.nan_to_num(p))
    for L, z in MR:
        m, sd = _roll_mean(x, L), _roll_std(x, L)
        with np.errstate(invalid="ignore", divide="ignore"):
            zz = (x - m) / sd
        rows.append(np.where(zz > z, -1.0, np.where(zz < -z, 1.0, 0.0)))
    rows.append(np.ones(n))
    rows.append(-np.ones(n))
    return np.array(rows)


def net_series(P: np.ndarray, r: np.ndarray, cost: float) -> np.ndarray:
    """Per-bar return of each rule after cost. P[:, t] is held from the close of bar t to the close of bar t+1."""
    n = P.shape[1]
    gross = P[:, : n - 1] * r[None, 1:]
    prev = np.concatenate([np.zeros((P.shape[0], 1)), P[:, : n - 2]], axis=1)
    return gross - np.abs(P[:, : n - 1] - prev) * (cost / 2.0)


# ---------------------------------------------------------------- walk-forward

def fold_plan(n: int, train_frac: float = 0.35, test_frac: float = 0.05) -> List[Tuple[int, int]]:
    """(first test bar, end) pairs. Training is everything before the embargo, so it grows with time."""
    start = int(n * train_frac)
    L = max(100, int(n * test_frac))
    out, a = [], start
    while a + EMBARGO < n - 1:
        out.append((a + EMBARGO, min(a + EMBARGO + L, n - 1)))
        a += L
    return out


def walk_forward(c: np.ndarray, cost: float, plan=None, P=None) -> Dict:
    n = len(c)
    r = np.zeros(n)
    r[1:] = c[1:] / c[:-1] - 1.0
    P = positions(c) if P is None else P
    plan = plan or fold_plan(n)
    net = net_series(P, r, cost)                                   # rules x (n-1)
    cs1, cs2 = np.cumsum(net, axis=1), np.cumsum(net * net, axis=1)
    idx, pos_o, picks = [], [], []
    for lo, hi in plan:
        a = lo - EMBARGO
        if a < 30:
            continue
        m = cs1[:, a - 1] / a
        var = np.maximum(cs2[:, a - 1] / a - m * m, 1e-18)
        t = m / np.sqrt(var / a)
        best = int(np.argmax(t))
        use = t[best] > 0 and m[best] > 0
        picks.append(best if use else -1)
        rng = np.arange(lo, hi)
        idx.append(rng)
        pos_o.append(P[best, rng] if use else np.zeros(len(rng)))
    if not idx:
        return {"oos": np.array([]), "gross": np.array([]), "picks": [], "turn": 0.0, "pos": np.array([]), "idx": np.array([], int)}
    idx, pos = np.concatenate(idx), np.concatenate(pos_o)
    gross = pos * r[idx + 1]
    chg = np.abs(np.diff(np.concatenate([[0.0], pos])))
    return {"gross": gross, "chg": chg, "oos_net": lambda cst: gross - chg * (cst / 2.0), "picks": picks,
            "turn": float(chg.mean()), "idx": idx, "pos": pos}


def oos_mean(res: Dict, cost: float) -> float:
    return float(res["oos_net"](cost).mean()) if len(res.get("gross", [])) else 0.0


def surrogate(c: np.ndarray, block: int, rng) -> np.ndarray:
    """Same returns in a random order (blocks of `block`, 1 = plain shuffle with replacement): keeps drift and move size, drops trends and reversals."""
    r = np.log(c[1:] / c[:-1])
    n = len(r)
    nb = -(-n // block)
    starts = rng.integers(0, n - block + 1, size=nb)
    rr = r[(starts[:, None] + np.arange(block)[None, :]).ravel()[:n]]
    return c[0] * np.exp(np.concatenate([[0.0], np.cumsum(rr)]))


def evaluate(c: np.ndarray, cost: float, sims: int = 1000, block: int = 1, seed: int = 9, progress=None) -> Dict:
    n = len(c)
    plan = fold_plan(n)
    res = walk_forward(c, cost, plan)
    out = {"bars": n, "oos_bars": len(res["gross"]), "folds": len(plan)}
    if out["oos_bars"] < MIN_OOS:
        out["note"] = "too few unseen bars"
        return out
    real = oos_mean(res, cost)
    rng = np.random.default_rng(seed)
    sur = np.empty(sims)
    for i in range(sims):
        sur[i] = oos_mean(walk_forward(surrogate(c, block, rng), cost, plan), cost)
        if progress and (i + 1) % 100 == 0:
            progress(i + 1, sims)
    net = res["oos_net"](cost)
    names = rule_names()
    picked = [names[p] for p in res["picks"] if p >= 0]
    top = sorted({k: picked.count(k) for k in set(picked)}.items(), key=lambda kv: -kv[1])[:3]
    out.update({
        "gross_bps": float(res["gross"].mean() * 1e4), "net_bps": float(real * 1e4), "p": float((np.sum(sur >= real) + 1) / (sims + 1)),
        "sur_bps": float(sur.mean() * 1e4), "sur95_bps": float(np.quantile(sur, 0.95) * 1e4),
        "thirds_bps": [float(x.mean() * 1e4) for x in np.array_split(net, 3)],
        "net2_bps": float(res["oos_net"](2 * cost).mean() * 1e4),
        "turn": res["turn"], "flat_folds": sum(1 for p in res["picks"] if p < 0), "top": top, "cost_bps": cost * 1e4,
    })
    return out


def verdict(r: Dict, bh_ok: bool) -> str:
    if "note" in r:
        return "TOO FEW BARS"
    if r["net_bps"] <= 0:
        return "NOT PROFITABLE"
    stable = sum(1 for x in r["thirds_bps"] if x > 0) >= 2
    if r["p"] <= P_CLEAR and bh_ok and stable and r["net2_bps"] > 0:
        return "CLEARED"
    if r["p"] <= 0.25:
        return "PROMISING, NOT CONFIRMED"
    return "NO BETTER THAN CHANCE"


def judge(results: List[Dict]) -> None:
    """Fills r['verdict']. The correction counts real symbols only; controls get the same checks without being counted."""
    real = [r for r in results if not r["control"] and "note" not in r]
    flags = dict(zip(map(id, real), signal_bridge.benjamini_yekutieli([r["p"] for r in real]))) if real else {}
    for r in results:
        r["verdict"] = verdict(r, flags.get(id(r), False)) if not r["control"] else (
            "TOO FEW BARS" if "note" in r else ("FALSE ALARM" if r["net_bps"] > 0 and r["p"] <= P_CLEAR else "ok, nothing found"))


def format_report(results: List[Dict], gran: int) -> str:
    unit = {3600: "hourly", 14400: "4 hour", 86400: "daily"}.get(gran, f"{gran}s")
    cl = [r for r in results if not r["control"] and r["verdict"] == "CLEARED"]
    lines = [f"WALK-FORWARD RULE TEST  ({unit} bars, 38 rules, best rule chosen on the past only, scored on unseen bars)",
             f"CLEARED: {len(cl)} of {sum(1 for r in results if not r['control'])} symbols", "",
             "symbol      bars  unseen  gross  net    luck avg  p      thirds (bps/bar)     net x2cost  trades/100  verdict"]
    for r in sorted(results, key=lambda r: (r["control"], r.get("p", 1))):
        tag = r["symbol"] + (" (control)" if r["control"] else "")
        if "note" in r:
            lines.append(f"{tag:<11}{r['bars']:>5}  {r['oos_bars']:>6}  {r['note']}")
            continue
        th = " ".join(f"{x:+.2f}" for x in r["thirds_bps"])
        lines.append(f"{tag:<11}{r['bars']:>5}  {r['oos_bars']:>6}  {r['gross_bps']:+5.2f}  {r['net_bps']:+5.2f}  {r['sur_bps']:+7.2f}  "
                     f"{r['p']:.3f}  {th:<20} {r['net2_bps']:+8.2f}  {r['turn'] * 100:9.1f}   {r['verdict']}")
    lines += ["", "Rules picked most often, and folds where no rule was positive on its past (so nothing was traded):"]
    for r in results:
        if "top" in r:
            lines.append(f"  {r['symbol']:<10} " + ", ".join(f"{k} x{v}" for k, v in r["top"]) + f";  flat in {r['flat_folds']} folds;  spread used {r['cost_bps']:.1f} bps")
    ctrl = [r for r in results if r["control"] and "note" not in r]
    if ctrl:
        bad = sum(1 for r in ctrl if r["verdict"] == "FALSE ALARM")
        lines += ["", f"Controls (random walks by design): {bad} false alarm(s) of {len(ctrl)}. Any false alarm means the other results are not trustworthy."]
    lines += ["", "gross/net = average per bar in bps of the unseen bars, before/after spread. 'luck avg' = what the same pick-then-trade",
              "procedure averages on shuffled prices. p = share of shuffled runs that did as well as the real one.",
              "trades/100 = position changes per 100 bars; each costs half the spread.", "", trials.line()]
    return "\n".join(lines)


# ---------------------------------------------------------------- data and CLI

def load_bars(symbol: str, gran: int, pages: int, cache_dir: str = DATA_DIR, fetcher=None, max_age: int = 6 * 3600):
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, f"{symbol}_{gran}.csv")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < max_age:
        return candles.load_ohlc_csv(path)
    import asyncio
    fetcher = fetcher or (lambda s, g, p: deriv_history.to_arrays(asyncio.run(deriv_history._fetch_async(s, g, p))))
    d = fetcher(symbol, gran, pages)
    if len(d["close"]) < 800:
        raise RuntimeError(f"only {len(d['close'])} bars came back")
    candles.save_ohlc_csv(path, d)
    return d


def load_csv(path: str) -> np.ndarray:
    """Closing prices, oldest first, from a bar export. Accepts MT5 History Center exports (2020.01.02,00:00,O,H,L,C,V),
    Stooq or Yahoo style files with a header (Date,Open,High,Low,Close), and this package's own epoch files.
    Rows are sorted by date, so newest-first files work."""
    import csv
    import re
    date_re = re.compile(r"^\d{4}[-./]\d{2}[-./]\d{2}")
    rows = []
    with open(path, newline="") as f:
        for row in csv.reader(f):
            if len(row) == 1:
                row = re.split(r"[;\t ]+", row[0].strip())
            cells = [x.strip().strip('"<>') for x in row if x.strip()]
            if len(cells) < 5:
                continue
            key, rest = None, cells[1:]
            if date_re.match(cells[0]):
                key = cells[0].replace("-", ".").replace("/", ".")
                if re.match(r"^\d{1,2}:\d{2}", cells[1]):          # MT5 puts the time in its own column
                    key += " " + cells[1].zfill(5)
                    rest = cells[2:]
            elif re.match(r"^\d{9,}$", cells[0]):
                key = "%015d" % int(cells[0])
            if key is None:
                continue
            try:
                nums = [float(x) for x in rest[:4]]
            except ValueError:
                continue
            if len(nums) == 4 and nums[3] > 0:
                rows.append((key, nums[3]))                          # open, high, low, close
    if len(rows) < 800:
        raise ValueError(f"only {len(rows)} usable bars in {path}; need at least 800")
    rows.sort(key=lambda kv: kv[0])
    return np.array([v for _, v in rows])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    ap.add_argument("--controls", default=",".join(CONTROLS))
    ap.add_argument("--gran", type=int, default=3600, help="bar size in seconds: 3600, 14400 or 86400")
    ap.add_argument("--pages", type=int, default=12, help="pages of 5000 bars, newest first")
    ap.add_argument("--sims", type=int, default=1000, help="shuffled-price runs for the p value")
    ap.add_argument("--csv", default=None, help="test one local bar export instead of downloading (oldest or newest first)")
    ap.add_argument("--name", default="frxXAUUSD", help="symbol name for the spread assumption when using --csv")
    ap.add_argument("--block", type=int, default=1, help="block length of the shuffled paths; 1 destroys all serial structure")
    a = ap.parse_args(argv)
    deriv_history.PROGRESS = lambda n, pg: print(f"    page {pg}, {n} bars", flush=True) if pg % 4 == 0 else None
    if a.csv:
        c = load_csv(a.csv)
        sym = a.name
        cost = signal_bridge.cost_fraction(sym, float(np.mean(c)))
        print(f"{a.csv}: {len(c)} bars, spread {cost * 1e4:.1f} bps round trip; running {a.sims} shuffled-price tests", flush=True)
        r = evaluate(c[-MAX_BARS:], cost, a.sims, a.block, progress=lambda i, s: print(f"    {i}/{s}", flush=True))
        trials.record("walk-forward rules", len(rule_names()))
        r.update({"symbol": sym, "control": False})
        judge([r])
        print()
        print(format_report([r], a.gran))
        return
    results = []
    todo = [(s.strip(), False) for s in a.symbols.split(",") if s.strip()] + [(s.strip(), True) for s in a.controls.split(",") if s.strip()]
    for sym, control in todo:
        print(f"{sym}{' (control)' if control else ''}: loading bars ...", flush=True)
        try:
            d = load_bars(sym, a.gran, a.pages)
            c = d["close"][-MAX_BARS:]
            cost = signal_bridge.cost_fraction(sym, float(np.mean(c)))
            print(f"  {len(c)} bars, spread {cost * 1e4:.1f} bps round trip; running {a.sims} shuffled-price tests", flush=True)
            r = evaluate(c, cost, a.sims, a.block, progress=lambda i, s: print(f"    {i}/{s}", flush=True))
            trials.record("walk-forward rules", len(rule_names()))
        except Exception as e:
            print(f"  {sym}: skipped ({str(e)[:100]})", flush=True)
            continue
        r.update({"symbol": sym, "control": control})
        results.append(r)
    if results:
        judge(results)
        print()
        print(format_report(results, a.gran))


if __name__ == "__main__":
    main()
