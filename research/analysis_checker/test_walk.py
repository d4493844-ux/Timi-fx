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


class CsvAndCost(unittest.TestCase):
    def _files(self):
        import datetime
        n = 900
        c = 2000 + np.cumsum(np.random.default_rng(1).normal(0, 5, n))
        dates = [datetime.date(2020, 1, 1) + datetime.timedelta(days=i) for i in range(n)]
        d = tempfile.mkdtemp()
        def w(name, lines):
            p = os.path.join(d, name)
            with open(p, "w") as f:
                f.write("\n".join(lines))
            return p
        mt5 = w("mt5.csv", [f"{x.strftime('%Y.%m.%d')},00:00,{v},{v + 1},{v - 1},{v + 0.5},100" for x, v in zip(dates, c)])
        stooq = w("s.csv", ["Date,Open,High,Low,Close,Volume"] + [f"{x.isoformat()},{v},{v + 1},{v - 1},{v + 0.5},0" for x, v in zip(dates, c)][::-1])
        epoch = w("e.csv", ["epoch,open,high,low,close"] + [f"{int(1.6e9) + i * 86400},{v},{v + 1},{v - 1},{v + 0.5}" for i, v in enumerate(c)])
        short = w("short.csv", [f"2020.01.0{i},00:00,1,2,0.5,1.5,1" for i in range(1, 9)])
        return c, mt5, stooq, epoch, short

    def test_formats_and_order(self):
        c, mt5, stooq, epoch, short = self._files()
        for p in (mt5, stooq, epoch):
            self.assertTrue(np.allclose(wf.load_csv(p), c + 0.5))
        with self.assertRaises(ValueError):
            wf.load_csv(short)

    def test_silver_spread_is_not_gold_sized(self):
        from analysis_checker import signal_bridge as sb
        silver = sb.cost_fraction("frxXAGUSD", 70.0) * 1e4
        gold = sb.cost_fraction("frxXAUUSD", 2000.0) * 1e4
        self.assertLess(silver, 8.0)
        self.assertGreater(silver, 1.0)
        self.assertAlmostEqual(gold, 3.0 * 0.1 / 2000.0 * 1e4, places=6)


class YahooFile(unittest.TestCase):
    def test_two_level_columns_come_out_in_ohlc_order(self):
        try:
            import pandas as pd
        except ImportError:
            self.skipTest("pandas not installed")
        from analysis_checker import fetch_yahoo
        idx = pd.date_range("2020-01-01", periods=900, freq="D")
        c = 2000 + np.cumsum(np.random.default_rng(2).normal(0, 5, 900))
        cols = pd.MultiIndex.from_tuples([("Close", "GC=F"), ("High", "GC=F"), ("Low", "GC=F"), ("Open", "GC=F"), ("Volume", "GC=F")])
        df = pd.DataFrame(np.column_stack([c, c + 1, c - 1, c - 0.5, np.zeros(900)]), index=idx, columns=cols)
        path = os.path.join(tempfile.mkdtemp(), "g.csv")
        self.assertEqual(fetch_yahoo.to_ohlc_csv(df, path), 900)
        self.assertTrue(np.allclose(wf.load_csv(path), c))


if __name__ == "__main__":
    unittest.main()
