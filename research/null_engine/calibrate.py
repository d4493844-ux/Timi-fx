"""
Calibration: does the engine find an edge when one exists, and stay quiet when
there is none?

Two scenarios per run:
  noise    returns with no structure (fat-tailed random walk). Any SUPPORTED
           verdict here is a false alarm.
  planted  returns with a known, small amount of momentum (AR(1) phi).
           A SUPPORTED verdict here is a correct detection.

The same trades are also scored by legacy_gate(), a port of the old
significance_suite.js rule (70/30 split with <10pp win-rate drop, bootstrap CI
above zero, sign-flip permutation p<0.05, all three required), so the two
verdict rules can be compared on identical data.

    python3 research/null_engine/run.py calibrate --series 100
"""
import math
from typing import Dict, List

import numpy as np

from .core import (extract_trades, make_grid, run_fixed, run_tuned, bootstrap_ci)
from .strategies import momentum


def simulate_prices(n: int, phi: float, seed: int, sigma: float = 0.001) -> List[float]:
    """Fat-tailed (t, 5 dof) returns with AR(1) coefficient phi."""
    rng = np.random.default_rng(seed)
    e = rng.standard_t(5, n) / math.sqrt(5 / 3) * sigma
    r = np.zeros(n)
    for i in range(1, n):
        r[i] = phi * r[i - 1] + e[i]
    return list(100 * np.exp(np.cumsum(r)))


def legacy_gate(trades, seed=1) -> bool:
    """Port of the old significance_suite.js verdict (LIKELY REAL = all three pass)."""
    n = len(trades)
    if n < 20:
        return False
    rng = np.random.default_rng(seed)
    net = np.array([t.net for t in trades])
    won = net > 0
    cut = int(n * 0.7)
    tr_wr, te_wr = won[:cut].mean(), won[cut:].mean()
    oos_ok = net[cut:].sum() > 0 and (tr_wr - te_wr) < 0.10
    lo, _ = bootstrap_ci(net, rng, n_boot=2000)
    boot_ok = lo > 0
    mags = np.abs(net)
    real = net.sum()
    beat = 0
    for _ in range(2000):
        beat += (mags * np.where(rng.random(n) < 0.5, -1, 1)).sum() >= real
    perm_ok = beat / 2000 < 0.05
    return bool(oos_ok and boot_ok and perm_ok)


def scenario(phi: float, series: int, n_bars: int = 1500, cost: float = 0.0,
             base_seed: int = 1000) -> Dict:
    grid = make_grid(lb=[1, 2, 3, 5, 10])
    tuned = {"SUPPORTED": 0, "PROMISING, NOT CONFIRMED": 0, "NO BETTER THAN CHANCE": 0,
             "NOT PROFITABLE": 0, "TOO FEW TRADES": 0}
    fixed_supported = legacy_pass = 0
    for s in range(series):
        px = simulate_prices(n_bars, phi, base_seed + s)
        r = run_tuned(px, momentum, grid, cost=cost, n_sims=500, n_boot=500, seed=s)
        tuned[r["verdict"]] += 1
        # fixed-rule comparison on a single pre-chosen rule (lb=1), no tuning
        pos = momentum(px, 1)
        fr = run_fixed(px, pos, cost, n_sims=500, n_boot=500, seed=s)
        fixed_supported += fr["verdict"] == "SUPPORTED"
        legacy_pass += legacy_gate(extract_trades(px, pos, cost), seed=s)
    return {"phi": phi, "series": series, "tuned": tuned,
            "fixed_new_supported": fixed_supported, "fixed_legacy_pass": legacy_pass}


def run(series: int = 100) -> str:
    rows = [scenario(phi, series) for phi in (0.0, 0.05, 0.10, 0.20)]
    L = ["=" * 72, "CALIBRATION (1500 bars per series, zero cost, momentum family)", "=" * 72,
         f"{series} synthetic series per row. phi = 0 means pure noise.", "",
         f"{'phi':>5} | {'tuned+walk-forward: SUPPORTED':>30} | "
         f"{'fixed rule: new verdict':>24} | {'fixed rule: legacy gate':>24}",
         "-" * 72]
    for r in rows:
        k = r["series"]
        L.append(f"{r['phi']:>5.2f} | {100 * r['tuned']['SUPPORTED'] / k:>29.0f}% | "
                 f"{100 * r['fixed_new_supported'] / k:>23.0f}% | "
                 f"{100 * r['fixed_legacy_pass'] / k:>23.0f}%")
    L += ["", "Row phi=0.00 is the false-alarm rate (lower is better).",
          "Rows phi>0 are detection rates for a planted edge (higher is better).",
          "", "Full verdict mix for the tuned engine:"]
    for r in rows:
        mix = ", ".join(f"{v}={c}" for v, c in r["tuned"].items() if c)
        L.append(f"  phi={r['phi']:.2f}: {mix}")
    return "\n".join(L)
