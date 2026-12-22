#!/usr/bin/env python3
"""
TIMI null engine v2 command line.

  python3 research/null_engine/run.py demo
  python3 research/null_engine/run.py calibrate [--series 100]
  python3 research/null_engine/run.py csv ml/data/frxEURUSD.csv \
        --strategy momentum --grid lb=5,10,20,60 --cost-bps 1
  python3 research/null_engine/run.py csv FILE --strategy ema_cross \
        --grid fast=8 slow=21 --mode fixed

csv mode reads the "close" column. --grid takes name=v1,v2,... pairs; all
combinations are tried. --mode tuned (default) is walk-forward; --mode fixed
judges one rule set that was not tuned on this data (grid must have one point).
--cost-bps is the round-trip cost in basis points.
"""
import argparse
import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from null_engine import (format_report, make_grid, run_fixed_strategy, run_tuned)  # noqa: E402
from null_engine import strategies  # noqa: E402
from null_engine.calibrate import run as run_calibration, simulate_prices  # noqa: E402


def _val(s):
    try:
        return int(s)
    except ValueError:
        return float(s)


def load_closes(path):
    with open(path, newline="") as f:
        return [float(r["close"]) for r in csv.DictReader(f) if r.get("close")]


def parse_grid(items):
    lists = {}
    for it in items:
        k, v = it.split("=", 1)
        lists[k] = [_val(x) for x in v.split(",")]
    return make_grid(**lists)


def _json_safe(o):
    if isinstance(o, dict):
        return {str(k): _json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_json_safe(v) for v in o]
    if isinstance(o, float) and (o != o or o in (float("inf"), float("-inf"))):
        return None
    return o


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    c = sub.add_parser("calibrate")
    c.add_argument("--series", type=int, default=100)
    f = sub.add_parser("csv")
    f.add_argument("path")
    f.add_argument("--strategy", required=True, choices=sorted(strategies.REGISTRY))
    f.add_argument("--grid", nargs="+", required=True)
    f.add_argument("--cost-bps", type=float, default=0.0)
    f.add_argument("--mode", choices=["tuned", "fixed"], default="tuned")
    f.add_argument("--folds", type=int, default=4)
    f.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if a.cmd == "calibrate":
        print(run_calibration(a.series))
        return
    if a.cmd == "demo":
        grid = make_grid(lb=[1, 2, 3, 5, 10])
        for title, phi in (("DEMO: pure noise (no edge exists)", 0.0),
                           ("DEMO: planted momentum edge (phi=0.15)", 0.15)):
            px = simulate_prices(1500, phi, seed=11)
            print(format_report(title, run_tuned(px, strategies.momentum, grid)))
            print()
        return
    closes = load_closes(a.path)
    fn = strategies.REGISTRY[a.strategy]
    grid = parse_grid(a.grid)
    cost = a.cost_bps / 10000.0
    if a.mode == "fixed":
        if len(grid) != 1:
            sys.exit("fixed mode needs exactly one parameter set")
        res = run_fixed_strategy(closes, fn, grid[0], cost)
    else:
        res = run_tuned(closes, fn, grid, cost, n_folds=a.folds)
    title = f"{os.path.basename(a.path)}  {a.strategy}  {a.mode}  cost {a.cost_bps} bps  bars {len(closes)}"
    if a.json:
        print(json.dumps(_json_safe(res), indent=2, default=str))
    else:
        print(format_report(title, res))


if __name__ == "__main__":
    main()
