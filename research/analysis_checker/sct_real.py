#!/usr/bin/env python3
"""
SCT on real prices: how often and how long real markets lean, and whether it holds on unseen data.

For each symbol and timeframe it downloads candle history, cuts it into non-overlapping windows and
computes the directional reading (R_dir) and the shape reading (R_shape) on each one. Then:

  STEP 1  How often each reading fires, against the 1% it should fire by luck, and how long the runs of
          alarms last (how long a lean lasts).
  STEP 2  The history is split by time. The older part is the calibration set, the newer part is unseen.
          A series is FLAGGED only if it leans more than luck allows on the older part, after correcting
          for how many series were tried. A flagged series HOLDS only if, on the unseen part, it still fires
          more than luck allows AND the counterwalk bet still makes money after the spread.

Everything is fixed before the data is seen: windows, alarm level, split, spreads and the verdict rules.

    pip3 install --user numpy websockets
    python3 research/analysis_checker/sct_real.py
    python3 research/analysis_checker/sct_real.py --symbols frxXAUUSD,R_75 --pages-1m 80
    python3 research/analysis_checker/sct_real.py --offline ml/data          # the repo's 1-minute snapshot only
    python3 research/analysis_checker/sct_real.py --spread frxXAUUSD=3 --yahoo

Data: Deriv's public websocket (1-minute, 1-hour and daily candles). With --yahoo, gold and FX daily bars
since 2000 are also taken from Yahoo when Deriv's daily history is shorter. Report goes to
research/analysis_checker/data/sct_real_report.txt (not committed).
"""
import argparse
import asyncio
import math
import os
import sys
import time
from typing import Dict, List, Optional, Tuple

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from analysis_checker import sct_index as sx          # noqa: E402
from analysis_checker.candles import clean, load_ohlc_csv, save_ohlc_csv   # noqa: E402

DATA_DIR = os.path.join(HERE, "data")
REAL = ["frxXAUUSD", "frxEURUSD", "frxGBPUSD", "frxUSDJPY", "frxAUDUSD"]
CONTROL = ["R_75", "R_100", "BOOM500", "CRASH500", "JD75"]
YAHOO = {"frxXAUUSD": "GC=F", "frxEURUSD": "EURUSD=X", "frxGBPUSD": "GBPUSD=X",
         "frxUSDJPY": "USDJPY=X", "frxAUDUSD": "AUDUSD=X"}
# One round trip, in basis points of price. Conservative defaults; override with --spread SYMBOL=bps.
SPREAD_BPS = {"frxXAUUSD": 2.0, "frxEURUSD": 0.9, "frxGBPUSD": 1.0, "frxUSDJPY": 0.9, "frxAUDUSD": 2.0,
              "R_75": 4.0, "R_100": 4.0, "BOOM500": 4.0, "CRASH500": 4.0, "JD75": 4.0}
TF = {"1M": (60, 500), "1H": (3600, 500), "1D": (86400, 250)}     # granularity, window length


# ---------- data ----------
def deriv_fetch(symbol: str, gran: int, pages: int) -> Dict[str, np.ndarray]:
    from analysis_checker import deriv_history as dh
    candles = asyncio.run(dh._fetch_async(symbol, gran, pages))
    if len(candles) < 200:
        raise RuntimeError(f"Deriv returned only {len(candles)} candles")
    return dh.to_arrays(candles)


def cached(symbol: str, tf: str, pages: int, fetcher=deriv_fetch, max_age: float = 6 * 3600):
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, f"sct_{symbol}_{tf}.csv")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < max_age:
        return load_ohlc_csv(path), "cache"
    d = fetcher(symbol, TF[tf][0], pages)
    save_ohlc_csv(path, d)
    return d, "Deriv"


def yahoo_daily(symbol: str) -> Optional[Dict[str, np.ndarray]]:
    try:
        import yfinance as yf
    except ImportError:
        import subprocess
        subprocess.check_call([sys.executable, "-m", "pip", "install", "--user", "-q", "yfinance"])
        import yfinance as yf
    df = yf.download(YAHOO[symbol], start="2000-01-01", auto_adjust=False, progress=False)
    if df is None or len(df) == 0:
        return None
    df.columns = [c[0] if isinstance(c, tuple) else c for c in df.columns]
    df = df[["Open", "High", "Low", "Close"]].dropna()
    ep = np.array([t.timestamp() for t in df.index.to_pydatetime()], float)
    return clean({"epoch": ep, "open": df["Open"].to_numpy(float), "high": df["High"].to_numpy(float),
                  "low": df["Low"].to_numpy(float), "close": df["Close"].to_numpy(float)})


def returns(d: Dict[str, np.ndarray], gran: int) -> Tuple[np.ndarray, np.ndarray]:
    """Log returns between consecutive closes, dropping returns across market closures."""
    c, ep = d["close"], d["epoch"]
    ok = (c[1:] > 0) & (c[:-1] > 0)
    gap = np.diff(ep)
    limit = 4 * 86400 if gran >= 86400 else 3 * gran
    keep = ok & (gap <= limit)
    r = np.log(c[1:] / c[:-1])
    return r[keep], ep[1:][keep]


# ---------- step 1 and 2 on one series ----------
def window_readings(r: np.ndarray, n: int) -> List[Dict]:
    out = []
    for i in range(len(r) // n):
        w = r[i * n:(i + 1) * n]
        ix = sx.index(w)
        ix["sign"] = float(np.sign(w.sum()))
        out.append(ix)
    return out


def runs(flags: List[bool]) -> List[int]:
    out, k = [], 0
    for f in flags:
        if f:
            k += 1
        elif k:
            out.append(k)
            k = 0
    if k:
        out.append(k)
    return out


def gated_bet(r: np.ndarray, n: int, thr: float, cost: float, step: Optional[int] = None) -> Dict:
    """The betting form: re-check the gate every `step` bars on the last n returns; while the gate is open,
    hold one unit in the direction of the estimated lean. Cost is charged per unit of position changed."""
    step = step or max(1, n // 10)
    T = len(r)
    pos = np.zeros(T)
    alarm, mu_win, phi = False, 0.0, 0.0
    for t in range(n, T - 1):
        if (t - n) % step == 0:
            w = r[t - n:t]
            alarm = sx.index(w)["R_dir"] > thr
        if alarm:
            pos[t] = np.sign(sx.lean_estimate(r[t - n:t], r[t - 1]))
    pnl = pos[:-1] * r[1:]
    turnover = float(np.abs(np.diff(np.concatenate([[0.0], pos]))).sum())
    active = pos[:-1] != 0
    gross = float(pnl.sum())
    net = gross - cost * turnover
    na = int(active.sum())
    tstat = float(pnl[active].mean() / pnl[active].std() * math.sqrt(na)) if na > 30 and pnl[active].std() > 0 else 0.0
    return {"active_bars": na, "active_share": na / max(T, 1), "gross_bps": gross * 1e4, "net_bps": net * 1e4,
            "trades": turnover / 2, "tstat_gross": tstat}


def analyse(name: str, r: np.ndarray, n: int, gran: int, alpha: float, split: float, cost: float) -> Dict:
    thr = sx.threshold(alpha)
    W = window_readings(r, n)
    if len(W) < 10:
        return {"name": name, "windows": len(W), "skip": "fewer than 10 windows"}
    cut = int(len(W) * split)
    res = {"name": name, "windows": len(W), "bars": len(r), "n": n, "gran": gran}
    for part, ws, rr in (("all", W, r), ("old", W[:cut], r[:cut * n]), ("new", W[cut:], r[cut * n:])):
        dflags = [w["R_dir"] > thr for w in ws]
        sflags = [w["R_shape"] > thr for w in ws]
        k, m = sum(dflags), len(ws)
        rl = runs(dflags)
        res[part] = {"windows": m, "dir_hits": k, "dir_share": k / m, "dir_p": sx.binom_sf(k, m, alpha),
                     "shape_share": sum(sflags) / m, "shape_p": sx.binom_sf(sum(sflags), m, alpha),
                     "run_mean": float(np.mean(rl)) if rl else 0.0, "run_max": max(rl) if rl else 0,
                     "up_share": (sum(1 for w, f in zip(ws, dflags) if f and w["sign"] > 0) / k) if k else float("nan")}
        if part != "all":
            res[part]["bet"] = gated_bet(rr, n, thr, cost)
    return res


def verdicts(results: List[Dict], fam_alpha: float = 0.05) -> None:
    live = [x for x in results if "skip" not in x]
    m = max(len(live), 1)
    for x in live:
        x["flagged"] = x["old"]["dir_p"] < fam_alpha / m
        if not x["flagged"]:
            x["verdict"] = "QUIET (no lean beyond luck on the older data)"
        elif x["new"]["dir_p"] < 0.05 and x["new"]["bet"]["net_bps"] > 0:
            x["verdict"] = "HOLDS (still leans on unseen data, and the bet beats the spread)"
        elif x["new"]["dir_p"] < 0.05:
            x["verdict"] = "LEANS BUT TOO SMALL (still leans on unseen data, but the bet loses after the spread)"
        else:
            x["verdict"] = "FADES (leaned on older data, gone on unseen data)"


# ---------- report ----------
def human_time(sec: float) -> str:
    if sec < 3600:
        return f"{sec / 60:.0f} min"
    if sec < 2 * 86400:
        return f"{sec / 3600:.1f} h"
    return f"{sec / 86400:.0f} days"


def report(results: List[Dict], alpha: float, split: float, notes: List[str]) -> str:
    L = [f"SCT REAL-DATA TEST   alarm level {alpha:.0%}, older part {split:.0%} / unseen part {1 - split:.0%}", ""]
    L += notes + [""] if notes else []
    L.append("STEP 1: how often each reading fires (luck alone gives about "
             f"{alpha:.0%}), and how long runs of directional alarms last")
    for x in results:
        if "skip" in x:
            L.append(f"  {x['name']:20s} skipped: {x['skip']}")
            continue
        a = x["all"]
        span = x["n"] * x["gran"]
        L.append(f"  {x['name']:20s} {x['windows']:5d} windows of {x['n']} bars ({human_time(span)} each)  "
                 f"R_dir {a['dir_share']:6.1%} (p {a['dir_p']:.3g})  R_shape {a['shape_share']:6.1%}  "
                 f"lean runs: mean {a['run_mean']:.1f} windows, longest {a['run_max']} "
                 f"(~{human_time(a['run_max'] * span) if a['run_max'] else '0'})")
    L += ["", "STEP 2: older data vs unseen data, with the counterwalk bet after the spread"]
    for x in results:
        if "skip" in x:
            continue
        o, nw = x["old"], x["new"]
        L.append(f"  {x['name']}")
        for lab, p in (("older ", o), ("unseen", nw)):
            b = p["bet"]
            L.append(f"     {lab}  R_dir {p['dir_share']:6.1%} (p {p['dir_p']:.3g})  bet in market {b['active_share']:5.1%}  "
                     f"gross {b['gross_bps']:+9.1f} bps  net {b['net_bps']:+9.1f} bps  trades {b['trades']:.0f}  "
                     f"t(gross) {b['tstat_gross']:+.2f}")
        L.append(f"     verdict: {x['verdict']}")
    held = [x["name"] for x in results if x.get("verdict", "").startswith("HOLDS")]
    L += ["", "BOTTOM LINE: " + (", ".join(held) + " held on unseen data." if held else
                                "nothing held on unseen data after the spread.")]
    return "\n".join(L)


def parse_spreads(items: List[str]) -> Dict[str, float]:
    out = dict(SPREAD_BPS)
    for it in items or []:
        k, v = it.split("=")
        out[k.strip()] = float(v)
    return out


def main(argv=None) -> str:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", default=",".join(REAL + CONTROL))
    ap.add_argument("--tfs", default="1M,1H,1D")
    ap.add_argument("--pages-1m", type=int, default=60, help="5,000 one-minute candles per page")
    ap.add_argument("--alpha", type=float, default=0.01)
    ap.add_argument("--split", type=float, default=0.7)
    ap.add_argument("--spread", action="append", default=[])
    ap.add_argument("--yahoo", action="store_true", help="daily gold and FX since 2000 from Yahoo")
    ap.add_argument("--offline", default="", help="folder of SYMBOL.csv 1-minute files (e.g. ml/data); no download")
    a = ap.parse_args(argv)
    spreads = parse_spreads(a.spread)
    pages = {"1M": a.pages_1m, "1H": 2, "1D": 2}
    results, notes = [], []
    for sym in [s.strip() for s in a.symbols.split(",") if s.strip()]:
        for tf in [t.strip() for t in a.tfs.split(",") if t.strip()]:
            gran, n = TF[tf]
            label = f"{sym} {tf}"
            try:
                if a.offline:
                    if tf != "1M":
                        continue
                    d, src = load_ohlc_csv(os.path.join(a.offline, f"{sym}.csv")), "offline file"
                else:
                    d, src = cached(sym, tf, pages[tf])
                    if tf == "1D" and a.yahoo and sym in YAHOO and len(d["epoch"]) < 3000:
                        y = yahoo_daily(sym)
                        if y is not None and len(y["epoch"]) > len(d["epoch"]):
                            d, src = y, f"Yahoo {YAHOO[sym]}"
            except Exception as e:
                results.append({"name": label, "skip": f"no data ({str(e)[:120]})"})
                continue
            r, ep = returns(d, gran)
            if len(ep):
                notes.append(f"  {label:20s} {len(r):7d} returns from {src}, "
                             f"{time.strftime('%Y-%m-%d', time.gmtime(ep[0]))} to {time.strftime('%Y-%m-%d', time.gmtime(ep[-1]))}")
            nn = n if len(r) >= 20 * n else max(100, len(r) // 20)   # short history: smaller windows, said in the report
            res = analyse(label, r, nn, gran, a.alpha, a.split, spreads.get(sym, 3.0) / 1e4)
            results.append(res)
    verdicts(results)
    txt = report(results, a.alpha, a.split, ["Data:"] + notes)
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(os.path.join(DATA_DIR, "sct_real_report.txt"), "w") as f:
        f.write(txt + "\n")
    print(txt)
    return txt


if __name__ == "__main__":
    main()
