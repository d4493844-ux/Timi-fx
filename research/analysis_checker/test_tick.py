import asyncio
import json
import os
import sys
import tempfile
import types
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import deriv_history as dh, tick_scalp as ts  # noqa: E402


def ticks(n=40000, phi=0.0, seed=1, sigma=2e-5):
    rng = np.random.default_rng(seed)
    r = np.zeros(n)
    e = rng.normal(0, sigma, n)
    for i in range(1, n):
        r[i] = phi * r[i - 1] + e[i]
    return {"t": 1_700_000_000.0 + np.arange(n), "p": 100.0 * np.exp(np.cumsum(r))}


class TickScalp(unittest.TestCase):
    def test_random_walk_not_cleared(self):
        res = ts.run_grid(ticks(), cost_frac=1e-5)
        self.assertEqual(len(res), 36)
        self.assertEqual(sum(r["verdict"] == "CLEARED" for r in res), 0)

    def test_planted_momentum_cleared_then_killed_by_cost(self):
        d = ticks(phi=0.6, seed=2)
        free = ts.run_grid(d, cost_frac=0.0)
        self.assertGreater(sum(r["verdict"] == "CLEARED" for r in free), 0)
        self.assertTrue(all(r["mode"] == "follow" for r in free if r["verdict"] == "CLEARED"))
        costly = ts.run_grid(d, cost_frac=5e-4)          # 5 bps against ~0.2 bps moves
        self.assertEqual(sum(r["verdict"] == "CLEARED" for r in costly), 0)

    def test_delay_removes_one_second_edge(self):
        d = ticks(phi=0.9, seed=4)                         # strong 1 tick memory, dies within a few seconds
        a = ts.run_variant(d, 3.0, 3.0, 0.0, "follow", 0.0, 0.0)
        b = ts.run_variant(d, 3.0, 3.0, 2.0, "follow", 0.0, 0.0)
        self.assertGreater(a["exp_bps"], b["exp_bps"])

    def test_no_lookahead(self):
        # future poisoning: changing ticks after a trade's exit must not change that trade
        d = ticks(n=6000, phi=0.3, seed=5)
        t, p = d["t"], d["p"]
        ok, move, e, x = ts.candidates(t, p, 3.0, 3.0, 1.0)
        i = 2000
        p2 = p.copy()
        p2[x[i] + 1:] *= 1.5
        ok2, move2, e2, x2 = ts.candidates(t, p2, 3.0, 3.0, 1.0)
        self.assertEqual(move[i], move2[i])
        self.assertEqual((e[i], x[i]), (e2[i], x2[i]))

    def test_sequential_and_profile_and_stop(self):
        d = ticks(n=5000, phi=0.2, seed=6)
        ok, move, e, x = ts.candidates(d["t"], d["p"], 3.0, 5.0, 0.0)
        sig = np.nonzero(ok & (np.abs(move) > 0))[0]
        keep = ts.pick_sequential(sig, d["t"], e, x)
        for a, b in zip(keep[:-1], keep[1:]):
            self.assertGreaterEqual(d["t"][e[b]], d["t"][x[a]])
        prof = ts.payoff_profile(np.array([0.001, 0.001, -0.01, 0.001, -0.002]))
        self.assertAlmostEqual(prof["worst_bps"], -100.0)
        self.assertEqual(prof["streak"], 1)
        side = np.sign(move[keep]) 
        loose = ts.trade_returns(d["p"], e[keep], x[keep], side, 0.0, None)
        tight = ts.trade_returns(d["p"], e[keep], x[keep], side, 0.0, 1e-5)
        p = np.array([100.0, 100.0, 98.0, 100.0])           # dips 2 percent then recovers
        e, x, sd = np.array([0]), np.array([3]), np.array([1.0])
        self.assertAlmostEqual(float(ts.trade_returns(p, e, x, sd, 0.0, None)[0]), 0.0)
        self.assertAlmostEqual(float(ts.trade_returns(p, e, x, sd, 0.0, 0.01)[0]), -0.02)   # gapped through the 1 percent stop

    def test_cache_and_report(self):
        d = ticks(n=5000)
        with tempfile.TemporaryDirectory() as t:
            out = ts.load_ticks("R_75", 3, cache_dir=t, fetcher=lambda s, p: d)
            again = ts.load_ticks("R_75", 3, cache_dir=t, fetcher=lambda s, p: 1 / 0)
        self.assertEqual(len(out["t"]), len(again["t"]))
        txt = ts.format_grid("R_75", d, 1e-5, ts.run_grid(d, 1e-5))
        self.assertIn("TICK SCALP TEST", txt)
        self.assertIn("Payoff shape", txt)

    def test_fetch_parses_history_and_pages(self):
        pages = [{"history": {"times": list(range(1000, 6000)), "prices": [1.0] * 5000}},
                 {"history": {"times": list(range(0, 1000)), "prices": [1.0] * 1000}},
                 {"history": {"times": [], "prices": []}}]

        class WS:
            n = 0

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def send(self, m):
                pass

            async def recv(self):
                r = pages[min(WS.n, 2)]
                WS.n += 1
                return json.dumps(r)
        old = sys.modules.get("websockets")
        sys.modules["websockets"] = types.SimpleNamespace(connect=lambda *a, **k: WS())
        dh.PAGE_DELAY = 0
        try:
            out = asyncio.run(ts._fetch_ticks_one("wss://x", "R_75", 5))
        finally:
            if old is not None:
                sys.modules["websockets"] = old
        self.assertEqual(len(out["t"]), 6000)
        self.assertTrue(np.all(np.diff(out["t"]) > 0))


if __name__ == "__main__":
    unittest.main()
