import os
import sys
import tempfile
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import candles, drift_regime_test as dr, signal_bridge as sb  # noqa: E402

T0 = 1.7e9


def bars_from_path(steps: np.ndarray, sub: int = 10, start: float = 1000.0):
    """One-minute OHLC from a path of sub-minute log steps (sub per bar)."""
    n = len(steps) // sub
    lp = np.log(start) + np.cumsum(steps[: n * sub])
    blk = lp.reshape(n, sub)
    prev = np.concatenate([[np.log(start)], blk[:-1, -1]])
    o = np.exp(prev)
    c = np.exp(blk[:, -1])
    h = np.maximum(np.exp(blk.max(1)), np.maximum(o, c))
    lo = np.minimum(np.exp(blk.min(1)), np.minimum(o, c))
    return {"epoch": T0 + 60.0 * np.arange(n), "open": o, "high": h, "low": lo, "close": c}


def driftless(weeks=20, bar_vol=5e-4, seed=1, sub=10):
    n = weeks * 7 * 1440 * sub
    return bars_from_path(np.random.default_rng(seed).normal(0, bar_vol / np.sqrt(sub), n), sub)


def drift_switch(weeks=20, bar_vol=5e-4, mean_len=20, drift_frac=0.6, seed=2, sub=10):
    """Bull, bear and sideways regimes of geometric length (mean_len bars on average). Inside a trending
    regime the drift per bar is drift_frac x the bar volatility. Zero drift overall, by symmetry."""
    rng = np.random.default_rng(seed)
    nb = weeks * 7 * 1440
    mu = np.empty(nb)
    i = 0
    while i < nb:
        k = int(rng.geometric(1.0 / mean_len))
        mu[i:i + k] = rng.choice([1.0, -1.0, 0.0]) * drift_frac * bar_vol
        i += k
    steps = rng.normal(0, bar_vol / np.sqrt(sub), nb * sub) + np.repeat(mu / sub, sub)
    return bars_from_path(steps, sub)


class TestSignal(unittest.TestCase):
    def test_no_lookahead(self):
        d = driftless(weeks=1, seed=3)
        z, s = dr.drift_z(d["close"], 20)
        c2 = d["close"].copy()
        cut = 5000
        c2[cut + 1:] *= np.exp(np.random.default_rng(9).normal(0, 0.01, len(c2) - cut - 1))
        z2, s2 = dr.drift_z(c2, 20)
        np.testing.assert_allclose(z[: cut + 1], z2[: cut + 1], equal_nan=True)
        np.testing.assert_allclose(s[: cut + 1], s2[: cut + 1], equal_nan=True)
        self.assertFalse(np.allclose(z[cut + 30: cut + 300], z2[cut + 30: cut + 300]))

    def test_matches_direct_formula(self):
        c = driftless(weeks=1, seed=4)["close"][:2000]
        z, s = dr.drift_z(c, 10)
        r = np.diff(np.log(c))
        i = 1500
        win = r[i - dr.VOL_WIN: i]          # r index i-1 is the return into bar i
        sig = win.std(ddof=1)
        self.assertAlmostEqual(s[i], sig, places=10)
        self.assertAlmostEqual(z[i], r[i - 10: i].sum() / (sig * np.sqrt(10)), places=8)
        self.assertTrue(np.all(np.isnan(z[: dr.VOL_WIN])))

    def test_regime_minutes(self):
        self.assertEqual(dr.regime_minutes("DSI10"), 10)
        self.assertEqual(dr.regime_minutes("DSI30"), 30)
        self.assertEqual(dr.regime_minutes("R_100"), 20)


class TestTrade(unittest.TestCase):
    def bars(self, o, h, lo, c):
        return {"open": np.array(o, float), "high": np.array(h, float), "low": np.array(lo, float),
                "close": np.array(c, float), "epoch": T0 + 60.0 * np.arange(len(o))}

    def test_gap_through_stop_fills_at_open(self):
        d = self.bars([100, 100, 100, 95, 95, 95], [100, 101, 100.5, 95, 95, 95],
                      [100, 99.5, 99.5, 94, 94, 94], [100, 100, 100, 95, 95, 95])
        t = dr.play_trade(d, 0, 1.0, 4, np.log(100 / 98))       # long from 100, stop 98, bar 3 opens at 95
        self.assertEqual(t["why"], "stop")
        self.assertAlmostEqual(t["gross"], -0.05)

    def test_stop_inside_bar_fills_at_stop(self):
        d = self.bars([100, 100, 100, 100, 100], [100, 101, 101, 101, 101], [100, 99.5, 97, 99, 99],
                      [100, 100, 100, 100, 100])
        t = dr.play_trade(d, 0, 1.0, 3, np.log(100 / 98))
        self.assertEqual(t["why"], "stop")
        self.assertAlmostEqual(t["gross"], 0.98 - 1, places=12)

    def test_short_time_stop(self):
        d = self.bars([100, 100, 99, 98, 97, 96], [100] * 6, [95] * 6, [100, 99, 98, 97, 96, 96])
        t = dr.play_trade(d, 0, -1.0, 3, np.log(110 / 100))
        self.assertEqual((t["why"], t["x"]), ("time", 4))
        self.assertAlmostEqual(t["gross"], -(97 / 100 - 1))

    def test_flip_exits_next_open(self):
        d = self.bars([100] * 8, [101] * 8, [99] * 8, [100] * 8)
        z = np.array([3, 3, 3, -0.1, 3, 3, 3, 3], float)
        t = dr.play_trade(d, 0, 1.0, 5, 0.5, z)
        self.assertEqual((t["why"], t["x"]), ("flip", 4))

    def test_one_position_at_a_time(self):
        d = drift_switch(weeks=2, seed=5)
        z, s = dr.drift_z(d["close"], 20)
        t = dr.run_rule(d, z, s, 1.5, 20, 9e-4)
        self.assertGreater(len(t["e"]), 50)
        self.assertTrue(np.all(t["e"][1:] > t["x"][:-1] - 1))
        self.assertTrue(np.all(t["e"] == t["sig"] + 1))


class TestWindows(unittest.TestCase):
    def test_folds_stay_clear_of_holdout(self):
        ep = T0 + 60.0 * np.arange(26 * 7 * 1440)
        folds, (hlo, hhi) = dr.split_windows(ep)
        self.assertGreaterEqual(len(folds), 3)
        for a, b, c, e in folds:
            self.assertLess(a, b)
            self.assertEqual(b, c)
            self.assertLessEqual(e, hlo)
        self.assertAlmostEqual((ep[-1] - ep[hlo]) / dr.WEEK, 3, places=2)

    def test_short_history_has_no_folds(self):
        folds, _ = dr.split_windows(T0 + 60.0 * np.arange(10 * 7 * 1440))
        self.assertEqual(folds, [])


class TestVerdicts(unittest.TestCase):
    def test_drift_switch_is_found(self):
        r = dr.evaluate(drift_switch(seed=6), "DSI20", 9.0)
        o = r["oos"]
        self.assertGreater(o["n"], dr.MIN_TRADES)
        self.assertGreater(o["exp_bps"], 0)
        self.assertGreater(o["exp_bps"], r["rand_bps"] + 5)
        self.assertLess(r["p"], 0.01)
        self.assertEqual(dr.verdict(o["n"], o["exp_bps"], r["p"], r["thirds_bps"], r["stress_bps"], True), "CLEARED")

    def test_driftless_loses_the_spread(self):
        r = dr.evaluate(driftless(seed=7), "DSI20", 9.0)
        o = r["oos"]
        self.assertGreater(o["n"], dr.MIN_TRADES)
        self.assertAlmostEqual(o["exp_bps"], -9.0, delta=4.0)
        self.assertAlmostEqual(r["rand_bps"], -9.0, delta=4.0)
        self.assertNotEqual(dr.verdict(o["n"], o["exp_bps"], r["p"], r["thirds_bps"], r["stress_bps"], True), "CLEARED")

    def test_verdict_rules(self):
        self.assertEqual(dr.verdict(50, 5, 0.001, [1, 1, 1], 2, True), "TOO FEW TRADES")
        self.assertEqual(dr.verdict(500, -1, 0.9, [1, 1, 1], -2, True), "NOT PROFITABLE")
        self.assertEqual(dr.verdict(500, 3, 0.01, [1, 1, 1], -1, True), "PROMISING, NOT CONFIRMED")   # dies at +50% spread
        self.assertEqual(dr.verdict(500, 3, 0.01, [1, -1, -1], 1, True), "PROMISING, NOT CONFIRMED")  # one good third
        self.assertEqual(dr.verdict(500, 3, 0.01, [1, 1, 1], 1, False), "PROMISING, NOT CONFIRMED")   # fails BY
        self.assertEqual(dr.verdict(500, 3, 0.6, [1, 1, 1], 1, True), "NO BETTER THAN CHANCE")


class TestPlumbing(unittest.TestCase):
    def test_holdout_log_counts_reopenings(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "log.json")
            self.assertEqual(dr.log_holdout("DSI10", 100, 200, p), 0)
            self.assertEqual(dr.log_holdout("DSI10", 150, 250, p), 1)
            self.assertEqual(dr.log_holdout("DSI20", 150, 250, p), 0)

    def test_main_runs_on_a_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "dsi.csv")
            candles.save_ohlc_csv(path, drift_switch(weeks=16, seed=8))
            old_dir, old_log = sb.DATA_DIR, dr.HOLDOUT_LOG
            sb.DATA_DIR, dr.HOLDOUT_LOG = tmp, os.path.join(tmp, "h.json")
            try:
                from io import StringIO
                from contextlib import redirect_stdout
                buf = StringIO()
                with redirect_stdout(buf):
                    dr.main(["DSI20", "--csv", path, "--open-holdout"])
                out = buf.getvalue()
            finally:
                sb.DATA_DIR, dr.HOLDOUT_LOG = old_dir, old_log
            self.assertIn("VERDICT", out)
            self.assertIn("HOLDOUT (opened)", out)
            self.assertTrue(os.path.exists(os.path.join(tmp, "drift_regime_DSI20_trades.csv")))
            self.assertTrue(os.path.exists(os.path.join(tmp, "h.json")))


if __name__ == "__main__":
    unittest.main()


class Power(unittest.TestCase):
    """A null result is only readable next to what the sample could have detected."""

    def _res(self, seed=5):
        return dr.evaluate(driftless(weeks=16, seed=seed), "DSI20", spread_bps=9.0, seed=seed)

    def test_the_detection_floor_is_computed(self):
        r = self._res()
        net = r["oos_net"]
        if len(net) < 2:
            self.skipTest("no unseen trades")
        import numpy as np
        want = 1.96 * float(np.std(net, ddof=1) * 1e4) / np.sqrt(len(net))
        self.assertAlmostEqual(r["detectable_bps"], want, places=9)

    def test_the_floor_shrinks_as_the_sample_grows(self):
        import numpy as np
        a = np.random.default_rng(1).normal(0, 1e-3, 100)
        b = np.random.default_rng(1).normal(0, 1e-3, 10000)
        fa = 1.96 * float(np.std(a, ddof=1) * 1e4) / np.sqrt(len(a))
        fb = 1.96 * float(np.std(b, ddof=1) * 1e4) / np.sqrt(len(b))
        self.assertLess(fb, fa)

    def test_a_thin_sample_is_called_missing_evidence_not_a_verdict(self):
        r = self._res()
        r["verdict"] = "TOO FEW TRADES"
        txt = dr.format_result(r)
        self.assertIn("missing evidence, not a negative", txt)

    def test_the_floor_is_printed_with_the_unseen_result(self):
        r = self._res()
        if r["oos"].get("n", 0) == 0:
            self.skipTest("no unseen trades")
        r["verdict"] = "NOT PROFITABLE"
        self.assertIn("can only detect an effect above", dr.format_result(r))
