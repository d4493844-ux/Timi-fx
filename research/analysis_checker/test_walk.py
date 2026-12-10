import os
import sys
import tempfile
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import walk_forward as wf  # noqa: E402


def series(n=8000, phi=0.0, seed=1, sig=1e-3):
    rng = np.random.default_rng(seed)
    e = rng.normal(0, sig, n)
    r = np.zeros(n)
    for i in range(1, n):
        r[i] = phi * r[i - 1] + e[i]
    return 100 * np.exp(np.cumsum(r))


class Rules(unittest.TestCase):
    def test_count_and_shape(self):
        c = series(3000)
        P = wf.positions(c)
        self.assertEqual(P.shape, (len(wf.rule_names()), 3000))
        self.assertEqual(len(wf.rule_names()), 38)
        self.assertTrue(set(np.unique(P)) <= {-1.0, 0.0, 1.0})

    def test_no_lookahead(self):
        c = series(3000, seed=4)
        k = 1500
        c2 = c.copy()
        c2[k + 1:] *= np.exp(np.random.default_rng(0).normal(0, 0.05, len(c2) - k - 1).cumsum())    # rewrite the future
        a, b = wf.positions(c), wf.positions(c2)
        self.assertTrue(np.array_equal(a[:, :k + 1], b[:, :k + 1]))

    def test_cost_charged_on_changes_only(self):
        c = series(500)
        r = np.zeros(500)
        r[1:] = c[1:] / c[:-1] - 1
        P = np.vstack([np.ones(500), np.where(np.arange(500) % 2 == 0, 1.0, -1.0)])
        free, paid = wf.net_series(P, r, 0.0), wf.net_series(P, r, 1e-3)
        self.assertAlmostEqual(float((free[0] - paid[0])[1:].sum()), 0.0, places=12)          # always long pays once, at the start
        self.assertAlmostEqual(float((free[0] - paid[0])[0]), 0.5e-3, places=12)
        self.assertAlmostEqual(float((free[1] - paid[1])[2:].mean()), 1e-3, places=9)         # a flip is two units, half the spread each


class Procedure(unittest.TestCase):
    def test_folds_never_overlap_training(self):
        plan = wf.fold_plan(8000)
        self.assertGreaterEqual(len(plan), 10)
        for (lo, hi), (lo2, _) in zip(plan, plan[1:]):
            self.assertLessEqual(hi, lo2)
        self.assertGreaterEqual(plan[0][0], int(8000 * 0.35) + wf.EMBARGO)

    def test_surrogate_keeps_length_and_start(self):
        c = series(1000)
        s = wf.surrogate(c, 1, np.random.default_rng(1))
        self.assertEqual(len(s), len(c))
        self.assertEqual(s[0], c[0])
        self.assertFalse(np.allclose(s, c))

    def test_random_walk_not_cleared(self):
        out = []
        for seed in (1, 2, 3, 4):
            r = wf.evaluate(series(8000, 0.0, seed), 1e-4, sims=150)
            r.update({"symbol": f"S{seed}", "control": False})
            out.append(r)
        wf.judge(out)
        self.assertEqual(sum(r["verdict"] == "CLEARED" for r in out), 0)

    def test_planted_momentum_found(self):
        r = wf.evaluate(series(8000, 0.3, 5), 1e-4, sims=200)
        r.update({"symbol": "M", "control": False})
        wf.judge([r])
        self.assertLessEqual(r["p"], 0.01)
        self.assertEqual(r["verdict"], "CLEARED")
        self.assertIn("mom", r["top"][0][0])

    def test_planted_reversal_found(self):
        r = wf.evaluate(series(8000, -0.3, 6), 1e-4, sims=200)
        self.assertLessEqual(r["p"], 0.01)
        self.assertTrue(r["top"][0][0].startswith(("mr", "-mom", "-brk", "-ma")))

    def test_edge_smaller_than_spread_not_cleared(self):
        r = wf.evaluate(series(8000, 0.25, 7), 5e-3, sims=150)      # 50 bps spread swamps a ~1 bps edge
        r.update({"symbol": "C", "control": False})
        wf.judge([r])
        self.assertNotEqual(r["verdict"], "CLEARED")

    def test_control_false_alarm_label(self):
        r = wf.evaluate(series(8000, 0.3, 5), 1e-4, sims=150)
        r.update({"symbol": "R_X", "control": True})
        wf.judge([r])
        self.assertEqual(r["verdict"], "FALSE ALARM")            # a planted effect in a "control" must raise the alarm

    def test_short_series_and_report(self):
        r = wf.evaluate(series(400), 1e-4, sims=20)
        self.assertIn("note", r)
        good = wf.evaluate(series(6000, 0.0, 2), 1e-4, sims=40)
        rows = [{**r, "symbol": "A", "control": False}, {**good, "symbol": "R_50", "control": True}]
        wf.judge(rows)
        txt = wf.format_report(rows, 3600)
        self.assertIn("WALK-FORWARD", txt)
        self.assertIn("(control)", txt)
        self.assertIn("Lifetime variants", txt)

    def test_load_bars_uses_cache(self):
        d = tempfile.mkdtemp()
        calls = []
        def fetch(sym, gran, pages):
            calls.append(sym)
            c = series(1000)
            return {"epoch": 1.7e9 + np.arange(1000) * 3600.0, "open": c, "high": c * 1.0001, "low": c * 0.9999, "close": c}
        a = wf.load_bars("X1", 3600, 2, cache_dir=d, fetcher=fetch)
        b = wf.load_bars("X1", 3600, 2, cache_dir=d, fetcher=fetch)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(a["close"]), len(b["close"]))


if __name__ == "__main__":
    unittest.main()
