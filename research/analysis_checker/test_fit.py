import os
import sys
import tempfile
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import execution as ex, fit_scan as fs  # noqa: E402


def walk(n=60000, vol_annual=1.0, seed=1, start=1000.0):
    """A driftless random walk, which is how Deriv builds the volatility indices."""
    per_tick = vol_annual / np.sqrt(365 * 24 * 60 * 30)
    r = np.random.default_rng(seed).normal(0, per_tick, n)
    return start * np.exp(np.cumsum(r))


class Fits(unittest.TestCase):
    def test_the_real_boom500_case(self):
        r = fs.fits(20.0, 0.87, 6048.47, 0.2)
        self.assertFalse(r["fits"])
        self.assertAlmostEqual(r["min_value"], 1209.69, places=2)
        self.assertAlmostEqual(r["needed_equity"], 1390.5, delta=1.0)
        self.assertAlmostEqual(r["forced_exposure"], 60.5, delta=0.1)

    def test_a_small_minimum_lot_fits(self):
        r = fs.fits(20.0, 0.87, 1600.0, 0.01)
        self.assertTrue(r["fits"])
        self.assertAlmostEqual(r["min_value"], 16.0, places=9)

    def test_the_boundary_is_exact(self):
        self.assertTrue(fs.fits(20.0, 0.87, 1740.0, 0.01)["fits"])        # 17.40 == budget
        self.assertFalse(fs.fits(20.0, 0.87, 1741.0, 0.01)["fits"])

    def test_needed_equity_inverts_the_cap(self):
        for price, lot, cap in ((6048.47, 0.2, 0.87), (1600.0, 0.01, 0.5), (9000.0, 0.1, 2.0)):
            need = fs.fits(20.0, cap, price, lot)["needed_equity"]
            self.assertTrue(fs.fits(need, cap, price, lot)["fits"])
            self.assertFalse(fs.fits(need * 0.99, cap, price, lot)["fits"])


class LotsFile(unittest.TestCase):
    def test_an_mt5_export_overrides_the_guesses(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "lots.csv")
        with open(p, "w") as f:
            f.write("R_100,0.5\n1HZ100V\t0.02\nBOOM500, 0.3\nnonsense line\n")
        t = fs.load_lots(p)
        self.assertEqual(t["R_100"], 0.5)
        self.assertEqual(t["1HZ100V"], 0.02)
        self.assertEqual(t["BOOM500"], 0.3)
        self.assertEqual(t["JD75"], fs.MIN_LOT["JD75"])      # untouched entries survive

    def test_every_table_key_is_uppercase(self):
        """stpRNG was the one mixed-case key, and it crashed the scan on an uppercased lookup."""
        for k in fs.MIN_LOT:
            self.assertEqual(k, k.upper(), f"{k} would never be found")

    def test_the_step_index_is_found(self):
        self.assertTrue(np.isfinite(fs.MIN_LOT.get("STPRNG", float("nan"))))
        rows = fs.scan(["stpRNG"], 20.0, 0.87, fs.MIN_LOT, loader=lambda s, p: walk(3000, seed=1, start=9000.0))
        self.assertNotIn("error", rows[0])
        self.assertTrue(np.isfinite(rows[0]["min_lot"]))

    def test_an_unknown_symbol_is_skipped_with_an_instruction(self):
        rows = fs.scan(["WHO_KNOWS"], 20.0, 0.87, fs.MIN_LOT, do_backtest=True,
                       loader=lambda s, p: walk(3000, seed=1, start=100.0))
        self.assertIn("lots-file", rows[0]["error"])
        self.assertIn("WHO_KNOWS", fs.format_scan(rows, 20.0, 0.87, 2.0, 20.0, 5, ex.SELL))

    def test_no_file_means_the_defaults(self):
        self.assertEqual(fs.load_lots(None), fs.MIN_LOT)


class TheoryMatchesMeasurement(unittest.TestCase):
    """The headline check: on a random walk the engine must reproduce minus-the-spread, not beat it."""

    def test_measured_result_matches_theory_within_error(self):
        for spread in (0.0, 2.0, 10.0):
            b = fs.backtest_symbol(walk(80000, seed=3), spread, 1.0, 0.01, 1e9, 5, 2, ex.SELL, 1e9, None)
            self.assertGreater(b["trades"], 500)
            z = (b["mean_bps"] - fs.theory_bps(spread)) / b["se_bps"]
            self.assertLess(abs(z), 4.0, f"spread {spread}: measured {b['mean_bps']:+.3f} vs theory {-spread:+.2f}")

    def test_both_sides_lose_the_same(self):
        a = fs.backtest_symbol(walk(80000, seed=5), 2.0, 1.0, 0.01, 1e9, 5, 2, ex.SELL, 1e9, None)
        b = fs.backtest_symbol(walk(80000, seed=5), 2.0, 1.0, 0.01, 1e9, 5, 2, ex.BUY, 1e9, None)
        self.assertLess(abs(a["mean_bps"] - b["mean_bps"]), 4 * (a["se_bps"] + b["se_bps"]))
        self.assertLess(a["mean_bps"], 0.0)
        self.assertLess(b["mean_bps"], 0.0)

    def test_a_longer_hold_does_not_change_expectancy(self):
        """More time in a random walk adds variance, not return. Only the spread per trade matters."""
        short = fs.backtest_symbol(walk(100000, seed=7), 2.0, 1.0, 0.01, 1e9, 3, 1, ex.SELL, 1e9, None)
        long = fs.backtest_symbol(walk(100000, seed=7), 2.0, 1.0, 0.01, 1e9, 30, 1, ex.SELL, 1e9, None)
        for b in (short, long):
            self.assertLess(abs(b["mean_bps"] - (-2.0)), 4 * b["se_bps"])

    def test_volatility_level_does_not_create_an_edge(self):
        for v in (0.1, 1.0, 2.5):
            b = fs.backtest_symbol(walk(80000, vol_annual=v, seed=11), 2.0, 1.0, 0.01, 1e9, 5, 2,
                                   ex.SELL, 1e9, None)
            self.assertLess(abs(b["mean_bps"] - (-2.0)), 4 * b["se_bps"], f"vol {v}")

    def test_a_planted_drift_is_detected(self):
        """A negative control for the control: if there WERE an edge the harness must see it."""
        # -2e-5 per tick over a 5-tick hold is about +1 bps to a short, half the 2 bps spread
        p = walk(80000, seed=13) * np.exp(-np.arange(80000) * 2e-5)
        b = fs.backtest_symbol(p, 2.0, 1.0, 0.01, 1e9, 5, 2, ex.SELL, 1e9, None)
        self.assertGreater(b["mean_bps"], -2.0 + 3 * b["se_bps"])
        self.assertAlmostEqual(b["mean_bps"], -1.0, delta=0.4)        # the drift shows up at its true size


class ScanAndReport(unittest.TestCase):
    def test_scan_uses_the_injected_loader_and_flags_fit(self):
        rows = fs.scan(["1HZ100V", "BOOM500"], 20.0, 0.87, {"1HZ100V": 0.01, "BOOM500": 0.2},
                       loader=lambda s, p: walk(3000, start=(1600.0 if s == "1HZ100V" else 6048.0)))
        self.assertTrue(rows[0]["fits"])
        self.assertFalse(rows[1]["fits"])

    def test_a_loader_failure_is_recorded_not_raised(self):
        def bad(s, p):
            raise RuntimeError("only 12 ticks came back")
        rows = fs.scan(["R_100"], 20.0, 0.87, fs.MIN_LOT, loader=bad)
        self.assertIn("error", rows[0])
        self.assertIn("R_100", fs.format_scan(rows, 20.0, 0.87, 2.0, 20.0, 5, ex.SELL))

    def test_report_states_theory_and_the_min_lot_caveat(self):
        rows = fs.scan(["1HZ100V"], 2000.0, 0.87, {"1HZ100V": 0.01}, do_backtest=True,
                       loader=lambda s, p: walk(40000, start=1600.0))
        txt = fs.format_scan(rows, 2000.0, 0.87, 2.0, 20.0, 5, ex.SELL)
        self.assertIn("Theory for a random walk", txt)
        self.assertIn("Verify each one in MT5", txt)
        self.assertIn("cryptographically secure", txt)

    def test_report_flags_a_result_that_beats_theory(self):
        rows = fs.scan(["X"], 2000.0, 0.87, {"X": 0.01}, do_backtest=True,
                       loader=lambda s, p: walk(60000, start=1000.0) * np.exp(-np.arange(60000) * 4e-6))
        txt = fs.format_scan(rows, 2000.0, 0.87, 2.0, 20.0, 5, ex.SELL)
        self.assertIn("beats theory, check for a bug", txt)

    def test_volatility_list_covers_both_tick_speeds(self):
        self.assertIn("R_100", fs.VOLATILITY)
        self.assertIn("1HZ100V", fs.VOLATILITY)
        self.assertEqual(len(fs.VOLATILITY), 10)


if __name__ == "__main__":
    unittest.main()
