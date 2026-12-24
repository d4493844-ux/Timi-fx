#!/usr/bin/env python3
"""
SCT live paper test. Run once an hour (the GitHub workflow sct_paper.yml does this for you).

Each run, for every symbol, it reads the latest closed 1-hour candles from Deriv and moves two paper
accounts forward, bar by bar, from where the last run stopped:

  GATED BET         The trading form of the theory. Holds one unit in the direction of the estimated lean
                    only while the directional reading R_dir is above the 1% alarm level, flat otherwise.
                    Charged the spread on every change of position. Tracked in basis points.
  DETECTOR ACCOUNT  The paper account of Proposition 3. Always bets a capped half-Kelly fraction of itself
                    on the estimated lean. On a fair market it reaches 100x its start at most 1% of the time,
                    however long it runs, so crossing 100x is the evidence that the market leans.

Nothing is backfilled: the first run only records a starting point, so every result is truly forward.
The ledger (ledger.csv), the state (state.json) and a plain summary (SUMMARY.md) live in --state-dir.

    python3 research/analysis_checker/sct_paper.py --state-dir sct_paper_ledger
    python3 research/analysis_checker/sct_paper.py --symbols frxXAUUSD,R_75 --state-dir /tmp/sct
"""
import argparse
import asyncio
import csv
import json
import math
import os
import sys
import time
from typing import Callable, Dict, List, Optional

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from analysis_checker import sct_index as sx          # noqa: E402
from analysis_checker.sct_real import CONTROL, REAL, SPREAD_BPS, parse_spreads   # noqa: E402

GRAN = 3600
N = 500                 # window, in 1-hour bars (about 3 weeks of trading hours)
ALPHA = 0.01
VILLE_TARGET = 1 / ALPHA
KELLY_SHARE = 0.5       # half Kelly
CAP_SIGMAS = 20         # never stake more than would be lost to a 20-sigma move
LEDGER_FIELDS = ["time_utc", "symbol", "close", "R_dir", "R_shape", "alarm", "lean_bps", "position",
                 "bar_bps", "gated_cum_bps", "detector_wealth"]


def deriv_latest(symbol: str) -> Dict[str, np.ndarray]:
    from analysis_checker import deriv_history as dh
    candles = asyncio.run(dh._fetch_async(symbol, GRAN, 1))      # one page = 5,000 hours
    return dh.to_arrays(candles)


def closed_bars(d: Dict[str, np.ndarray], now: float) -> Dict[str, np.ndarray]:
    keep = d["epoch"] + GRAN <= now          # drop the candle still forming
    return {k: v[keep] for k, v in d.items()}


def new_symbol_state() -> Dict:
    return {"last_epoch": None, "position": 0.0, "bet_sign": 0.0, "bet_frac": 0.0, "gated_bps": 0.0,
            "wealth": 1.0, "wealth_max": 1.0, "busts": 0, "bars": 0, "alarm_bars": 0, "trades": 0,
            "started": None, "crossed_100x": None}


def decide(r_window: np.ndarray, last_r: float, thr: float):
    ix = sx.index(r_window)
    lean = sx.lean_estimate(r_window, last_r)
    sd = float(r_window.std())
    alarm = ix["R_dir"] > thr
    pos = float(np.sign(lean)) if alarm else 0.0
    frac = 0.0
    if sd > 0:
        frac = min(KELLY_SHARE * abs(lean) / sd ** 2, 1.0 / (CAP_SIGMAS * sd))
    return ix, lean, alarm, pos, float(np.sign(lean)), frac


def step_symbol(sym: str, d: Dict[str, np.ndarray], st: Dict, cost: float, thr: float,
                ledger: List[Dict]) -> Dict:
    ep, c = d["epoch"], d["close"]
    if len(c) < N + 2:
        st["note"] = f"only {len(c)} closed bars, need {N + 2}"
        return st
    logr = np.log(c[1:] / c[:-1])
    if st["last_epoch"] is None:                       # first run: record the start, decide, no backfill
        i = len(c) - 1
        ix, lean, alarm, pos, s, f = decide(logr[i - N:i], logr[i - 1], thr)
        st.update(last_epoch=float(ep[i]), position=pos, bet_sign=s, bet_frac=f, started=float(ep[i]),
                  last_close=float(c[i]))
        if pos:
            st["gated_bps"] -= cost * 1e4 * abs(pos)
            st["trades"] += 1
        ledger.append(row(sym, ep[i], c[i], ix, alarm, lean, pos, 0.0, st))
        return st
    new = np.flatnonzero(ep > st["last_epoch"])
    for i in new:
        if i < N + 1:
            continue
        r_log = logr[i - 1]                            # move from bar i-1 close to bar i close
        r_simple = c[i] / c[i - 1] - 1
        gap = ep[i] - ep[i - 1] > 3 * GRAN            # market was closed: carry the position, mark the gap
        bar_bps = st["position"] * r_log * 1e4
        st["gated_bps"] += bar_bps
        w = st["wealth"] * (1 + st["bet_frac"] * st["bet_sign"] * r_simple)
        if w <= 0:
            st["busts"] += 1
            w = 1.0
        st["wealth"] = w
        st["wealth_max"] = max(st["wealth_max"], w)
        if st["crossed_100x"] is None and w >= VILLE_TARGET:
            st["crossed_100x"] = float(ep[i])
        st["bars"] += 1
        ix, lean, alarm, pos, s, f = decide(logr[i - N:i], r_log, thr)
        if pos != st["position"]:
            st["gated_bps"] -= cost * 1e4 * abs(pos - st["position"])
            st["trades"] += 1
        st["alarm_bars"] += int(alarm)
        st.update(position=pos, bet_sign=s, bet_frac=f, last_epoch=float(ep[i]), last_close=float(c[i]))
        if gap:
            st["gaps"] = st.get("gaps", 0) + 1
        ledger.append(row(sym, ep[i], c[i], ix, alarm, lean, pos, bar_bps, st))
    return st


def row(sym, e, c, ix, alarm, lean, pos, bar_bps, st) -> Dict:
    return {"time_utc": time.strftime("%Y-%m-%d %H:%M", time.gmtime(e)), "symbol": sym, "close": f"{c:.6g}",
            "R_dir": f"{ix['R_dir']:.3f}", "R_shape": f"{ix['R_shape']:.3f}", "alarm": int(alarm),
            "lean_bps": f"{lean * 1e4:.3f}", "position": int(pos), "bar_bps": f"{bar_bps:.2f}",
            "gated_cum_bps": f"{st['gated_bps']:.2f}", "detector_wealth": f"{st['wealth']:.5f}"}


def summary(state: Dict, now: float) -> str:
    L = ["# SCT live paper test", "",
         f"Last run: {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(now))}. One-hour bars from Deriv, "
         f"window {N} bars, alarm level {ALPHA:.0%}.", "",
         "Gated bet: one unit with the estimated lean while R_dir is above the alarm, after the spread. "
         "Detector account: crossing 100x is evidence (at the 1% level) that the market leans.", "",
         "| Symbol | Since | Hours | Hours alarmed | Gated bet, bps after spread | Trades | Detector account | Crossed 100x |",
         "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for sym, st in state["symbols"].items():
        since = time.strftime("%Y-%m-%d", time.gmtime(st["started"])) if st.get("started") else "-"
        share = st["alarm_bars"] / st["bars"] if st["bars"] else 0.0
        crossed = time.strftime("%Y-%m-%d", time.gmtime(st["crossed_100x"])) if st.get("crossed_100x") else "no"
        L.append(f"| {sym} | {since} | {st['bars']} | {share:.1%} | {st['gated_bps']:+.1f} | {st['trades']} | "
                 f"{st['wealth']:.3f}x (peak {st['wealth_max']:.3f}x) | {crossed} |")
    notes = [f"- {s}: {st['note']}" for s, st in state["symbols"].items() if st.get("note")]
    if notes:
        L += ["", "Notes:"] + notes
    L += ["", "On a fair market about 1% of hours are alarmed and the gated bet drifts down by the spread. "
          "The synthetics are the control: they should stay that way."]
    return "\n".join(L) + "\n"


def run(symbols: List[str], state_dir: str, spreads: Dict[str, float],
        fetcher: Callable[[str], Dict[str, np.ndarray]] = deriv_latest, now: Optional[float] = None) -> Dict:
    now = time.time() if now is None else now
    os.makedirs(state_dir, exist_ok=True)
    sp = os.path.join(state_dir, "state.json")
    state = json.load(open(sp)) if os.path.exists(sp) else {"symbols": {}}
    thr = sx.threshold(ALPHA)
    ledger: List[Dict] = []
    for sym in symbols:
        st = state["symbols"].get(sym) or new_symbol_state()
        st.pop("note", None)
        try:
            d = closed_bars(fetcher(sym), now)
            st = step_symbol(sym, d, st, spreads.get(sym, 3.0) / 1e4, thr, ledger)
        except Exception as e:
            st["note"] = f"skipped this run: {str(e)[:150]}"
        state["symbols"][sym] = st
    state["last_run"] = now
    with open(sp, "w") as f:
        json.dump(state, f, indent=1)
    lp = os.path.join(state_dir, "ledger.csv")
    new_file = not os.path.exists(lp)
    with open(lp, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=LEDGER_FIELDS)
        if new_file:
            w.writeheader()
        w.writerows(ledger)
    with open(os.path.join(state_dir, "SUMMARY.md"), "w") as f:
        f.write(summary(state, now))
    return state


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", default=",".join(REAL + CONTROL))
    ap.add_argument("--state-dir", default=os.path.join(HERE, "data", "sct_paper"))
    ap.add_argument("--spread", action="append", default=[])
    a = ap.parse_args(argv)
    st = run([s.strip() for s in a.symbols.split(",") if s.strip()], a.state_dir, parse_spreads(a.spread))
    print(summary(st, st["last_run"]))


if __name__ == "__main__":
    main()
