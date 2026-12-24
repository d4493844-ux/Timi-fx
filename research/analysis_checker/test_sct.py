#!/usr/bin/env python3
"""Offline tests for the SCT index, the real-data test and the paper engine. No network.

    python3 research/analysis_checker/test_sct.py
"""
import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from analysis_checker import sct_index as sx, sct_real as sr, sct_paper as sp   # noqa: E402

rng = np.random.default_rng(7)


def ar1(T, phi):
    e = rng.standard_normal(T)
    r = np.empty(T)
    r[0] = e[0]
    for t in range(1, T):
        r[t] = phi * r[t - 1] + e[t]
    return r


def garch(T):
    z = rng.standard_normal(T)
    r = np.empty(T)
    h = 1.0
    for t in range(T):
        r[t] = np.sqrt(h) * z[t]
        h = 0.05 + 0.10 * r[t] ** 2 + 0.85 * h
    return r


def shares(gen, W=400, n=500):
    r = gen(W * n)
    thr = sx.threshold(0.01)
    ix = [sx.index(r[i * n:(i + 1) * n]) for i in range(W)]
    return np.mean([x["R_dir"] > thr for x in ix]), np.mean([x["R_shape"] > thr for x in ix])


def test_helpers():
    assert abs(sx.norm_isf(0.01) - 2.326348) < 1e-5
    assert abs(sx.chi2_sf(11.0705, 5) - 0.05) < 1e-4
    assert abs(sx.binom_sf(1, 10, 0.5) - (1 - 0.5 ** 10)) < 1e-12


def test_null_rate():
    d, s = shares(rng.standard_normal, W=1500)
    assert d < 0.025, d
    assert s < 0.025, s


def test_garch_is_shape_not_direction():
    d, s = shares(garch)
    assert d < 0.035, d
    assert s > 0.3, s


def test_memory_found():
    d, _ = shares(lambda T: ar1(T, 0.2))
    assert d > 0.3, d


def test_flat_steps_do_not_break():
    r = np.round(rng.standard_normal(500), 0) * 1e-5       # many ties and zero moves
    ix = sx.index(r)
    assert np.isfinite(ix["R_dir"]) and np.isfinite(ix["R_shape"])


def test_verdicts():
    noise = rng.standard_normal(60 * 500) * 1e-3
    lean = ar1(60 * 500, 0.25) * 1e-3
    res = [sr.analyse("noise", noise, 500, 60, 0.01, 0.7, 0.0), sr.analyse("lean", lean, 500, 60, 0.01, 0.7, 0.0)]
    sr.verdicts(res)
    assert res[0]["verdict"].startswith("QUIET"), res[0]["verdict"]
    assert res[1]["flagged"] and res[1]["verdict"].startswith(("HOLDS", "LEANS")), res[1]["verdict"]
    txt = sr.report(res, 0.01, 0.7, [])
    assert "BOTTOM LINE" in txt


def test_returns_drop_closures():
    ep = np.array([0, 60, 120, 120 + 3 * 86400, 120 + 3 * 86400 + 60], float)
    d = {"epoch": ep, "close": np.array([1, 1.01, 1.02, 1.5, 1.51])}
    r, _ = sr.returns(d, 60)
    assert len(r) == 3 and r.max() < 0.02


def feed(trend=0.0, T=3000, seed=1):
    g = np.random.default_rng(seed)
    r = trend + 0.002 * g.standard_normal(T)
    c = 100 * np.exp(np.cumsum(r))
    ep = 1_700_000_000 + 3600 * np.arange(T, dtype=float)
    return {"epoch": ep, "open": c, "high": c, "low": c, "close": c}


def test_paper_forward_only():
    full = feed()
    with tempfile.TemporaryDirectory() as tmp:
        cut = {"n": 1000}
        fetch = lambda s: {k: v[:cut["n"]] for k, v in full.items()}
        now = lambda: full["epoch"][cut["n"] - 1] + 2 * 3600
        st = sp.run(["X"], tmp, {"X": 1.0}, fetch, now())
        x = st["symbols"]["X"]
        assert x["bars"] == 0 and x["started"] is not None          # first run: start point only
        cut["n"] = 1010
        st = sp.run(["X"], tmp, {"X": 1.0}, fetch, now())
        assert st["symbols"]["X"]["bars"] == 10, st["symbols"]["X"]["bars"]
        st = sp.run(["X"], tmp, {"X": 1.0}, fetch, now())              # nothing new: nothing moves
        assert st["symbols"]["X"]["bars"] == 10
        rows = open(os.path.join(tmp, "ledger.csv")).read().strip().splitlines()
        assert len(rows) == 1 + 11
        assert "Gated bet" in open(os.path.join(tmp, "SUMMARY.md")).read()


def test_paper_forming_candle_dropped():
    d = feed(T=600)
    out = sp.closed_bars(d, d["epoch"][-1] + 1800)
    assert len(out["epoch"]) == 599


def test_paper_finds_strong_lean():
    full = feed(trend=0.0006, T=4000, seed=3)
    with tempfile.TemporaryDirectory() as tmp:
        cut = {"n": 600}
        fetch = lambda s: {k: v[:cut["n"]] for k, v in full.items()}
        for n in range(600, 4001, 200):
            cut["n"] = n
            st = sp.run(["X"], tmp, {"X": 0.5}, fetch, full["epoch"][n - 1] + 2 * 3600)
        x = st["symbols"]["X"]
        assert x["gated_bps"] > 0 and x["wealth"] > 1 and x["busts"] == 0, x


def test_paper_fair_market_stays_quiet():
    full = feed(trend=0.0, T=3000, seed=4)
    with tempfile.TemporaryDirectory() as tmp:
        for n in range(600, 3001, 300):
            st = sp.run(["X"], tmp, {"X": 1.0}, lambda s, n=n: {k: v[:n] for k, v in full.items()},
                        full["epoch"][n - 1] + 2 * 3600)
        x = st["symbols"]["X"]
        assert x["wealth_max"] < 100 and x["busts"] == 0, x


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"{len(tests)} tests passed")
