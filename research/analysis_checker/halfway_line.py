#!/usr/bin/env python3
"""
Find the line that separates trades that go on to take profit from trades that turn,
using the "halfway" lines TIMI_v25 writes to timi_trades.csv.

Each halfway line is joined to its close line by position id. A trade "kept" its profit
when it closed above zero, and "turned" when it closed at or below zero after being
halfway. For every logged reading the script picks the single
best cut on the earlier 60% of trades (by time), then applies that same cut, unchanged,
to the later 40%. A line is only worth building if it still catches turners on the later
trades while touching few TP trades, and beats cutting the same number at random.

    python3 research/analysis_checker/halfway_line.py --trades timi_trades.csv
"""

from __future__ import annotations

import argparse
import csv
import random
import re
from typing import Dict, List, Optional, Sequence

FIELDS = ["age_min", "conf", "risk_m", "adv_spikes", "adv_spike_max_u", "secs_since_spike",
          "vol_60_600", "grind_u_min", "spread_pts", "hour", "guard_hl_min", "guard_life_pct", "entry_slip_u"]


def kv(text: str) -> Dict[str, str]:
    return {m.group(1): m.group(2) for m in re.finditer(r"(\w+)=([^\s,]+)", text)}


def load(path: str) -> List[Dict]:
    half, closes = {}, {}
    with open(path, newline="") as f:
        for r in csv.reader(f):
            if len(r) < 9 or r[0] == "time":
                continue
            note = ",".join(r[8:])
            d = kv(note)
            if r[1] == "halfway" and "position" in d:
                row = {"time": r[0], "symbol": r[2], "side": r[3]}
                for k in FIELDS + ["profit_r", "tp_r"]:
                    try:
                        row[k] = float(d[k]) if k in d else None
                    except ValueError:
                        row[k] = None
                half[d["position"]] = row
            elif r[1] == "close" and "position" in d and "pnl" in d:
                closes[d["position"]] = float(d["pnl"])
    out = []
    for pid, h in half.items():
        if pid not in closes:
            continue
        h["pid"], h["pnl"] = pid, closes[pid]
        out.append(h)
    out.sort(key=lambda x: x["time"])
    return out


def label(rows: Sequence[Dict], tp_usd: Dict[str, float]) -> None:
    for r in rows:
        r["label"] = "turned" if r["pnl"] <= 0 else "kept"


def best_cut(rows: Sequence[Dict], key: str):
    vals = sorted({r[key] for r in rows if r.get(key) is not None})
    nt = sum(r["label"] == "turned" for r in rows) or 1
    nk = sum(r["label"] == "kept" for r in rows) or 1
    best = None
    for th in vals:
        for side in (1, -1):
            flag = [r for r in rows if r.get(key) is not None and side * (r[key] - th) >= 0]
            if len(flag) < 3:
                continue
            c = sum(r["label"] == "turned" for r in flag) / nt
            t = sum(r["label"] == "kept" for r in flag) / nk
            if best is None or c - t > best[0]:
                best = (c - t, th, side)
    return best


def check(rows: Sequence[Dict], sims: int = 2000, seed: int = 1) -> List[Dict]:
    cut = int(len(rows) * 0.6)
    early, late = rows[:cut], rows[cut:]
    rng = random.Random(seed)
    out = []
    for key in FIELDS:
        b = best_cut(early, key)
        if not b:
            continue
        _, th, side = b
        flag = [r for r in late if r.get(key) is not None and side * (r[key] - th) >= 0]
        caught = sum(r["label"] == "turned" for r in flag)
        touched = sum(r["label"] == "kept" for r in flag)
        # random cuts of the same size on the later trades
        better = 0
        for _ in range(sims):
            pick = rng.sample(list(late), len(flag)) if len(flag) <= len(late) else list(late)
            if sum(r["label"] == "turned" for r in pick) >= caught:
                better += 1
        out.append(dict(field=key, cut=th, side=">=" if side > 0 else "<=", caught=caught,
                        turned=sum(r["label"] == "turned" for r in late), touched=touched,
                        kept=sum(r["label"] == "kept" for r in late), p=(better + 1) / (sims + 1)))
    return out


def main(argv: Optional[Sequence[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="halfway line finder")
    ap.add_argument("--trades", required=True)
    a = ap.parse_args(argv)
    rows = load(a.trades)
    label(rows, {})
    print(f"{len(rows)} trades reached halfway: {sum(r['label'] == 'turned' for r in rows)} turned, "
          f"{sum(r['label'] == 'kept' for r in rows)} kept a profit")
    if len(rows) < 60:
        print("Fewer than 60 halfway trades: too few to set a line that holds on later trades.")
    for r in check(rows):
        print(f"{r['field']:17s} {r['side']} {r['cut']:.3g}: later trades {r['caught']} of {r['turned']} turners caught, "
              f"{r['touched']} of {r['kept']} winners touched, random cuts do as well {r['p']:.0%} of the time")


if __name__ == "__main__":
    main()
