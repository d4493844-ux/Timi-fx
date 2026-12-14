import os
import sys
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import hour_vol as hv  # noqa: E402


def series(n_days: int, bars_per_day: int = 96, vol: float = 1.0, seed: int = 3,
           hot_hours=(), hot_mult: float = 1.0, cluster: float = 0.0):
    """Synthetic bars on a fixed grid.

    cluster > 0 gives volatility memory, which is what makes a naive shuffle null lie.
    hot_hours plants a genuine diurnal effect.
    """
    rng = np.random.default_rng(seed)
    step = 86400 // bars_per_day
    n = n_days * bars_per_day
    epoch = np.arange(n, dtype=np.int64) * step
    hour = (epoch // 3600) % 24

    scale = np.full(n, vol)
    for h in hot_hours:
        scale[hour == h] *= hot_mult
    if cluster > 0:                      # AR(1) in log volatility
        shock = rng.standard_normal(n)
        lv = np.zeros(n)
        for i in range(1, n):
            lv[i] = cluster * lv[i - 1] + 0.3 * shock[i]
        scale = scale * np.exp(lv)

    ret = rng.standard_normal(n) * scale
    close = 1000 + np.cumsum(ret)
    high = close + np.abs(rng.standard_normal(n)) * scale * 0.5
    low = close - np.abs(rng.standard_normal(n)) * scale * 0.5
    return {"epoch": epoch.astype(float), "high": high, "low": low, "close": close}


class TestClock(unittest.TestCase):
    def test_hour_of_respects_timezone(self):
        e = np.array([0, 3600, 7200, 86400 - 3600], dtype=float)
        np.testing.assert_array_equal(hv.hour_of(e, 0), [0, 1, 2, 23])
        np.testing.assert_array_equal(hv.hour_of(e, 1), [1, 2, 3, 0])
        # a negative offset must wrap, not go negative
        self.assertTrue((hv.hour_of(e, -5) >= 0).all())
        np.testing.assert_array_equal(hv.hour_of(np.array([0.0]), -5), [19])


class TestFlatSeries(unittest.TestCase):
    """A process with no clock dependence must not be called uneven."""

    def test_false_positive_rate_is_near_five_percent(self):
        """Calibration, not a single draw.

        A correctly sized test rejects a true null 5% of the time, so asserting p > 0.05 on
        one seed fails one run in twenty by construction. What matters is the RATE: across
        many clock-independent series it must sit near 0.05, not far above it.
        """
        rejects, trials = 0, 30
        for seed in range(trials):
            d = series(60, seed=100 + seed)
            r = hv.analyse(d["epoch"], d["high"], d["low"], d["close"],
                           n_perm=150, seed=seed)
            if r["range_test"]["enough"] and r["range_test"]["p"] <= 0.05:
                rejects += 1
        rate = rejects / trials
        # Binomial(30, 0.05) sits at or below 5 about 99% of the time.
        self.assertLessEqual(rejects, 5,
                             f"false positive rate {rate:.0%} is too high for a 5% test")

    def test_clustered_volatility_still_reads_flat(self):
        """THE POINT OF THE ROTATION NULL.

        Volatility memory makes a bar-shuffle null far too tight, so a naive test calls
        clustering a diurnal effect. Rotating the clock keeps the clustering intact, so a
        series with strong memory and no hour effect must still read flat.
        """
        d = series(120, seed=5, cluster=0.85)
        r = hv.analyse(d["epoch"], d["high"], d["low"], d["close"], n_perm=400)
        self.assertGreater(r["range_test"]["p"], 0.05,
                           "volatility clustering was mistaken for an hour effect")

    def test_clock_rotation_is_degenerate_on_a_regular_grid(self):
        """Records why the first version of this file was wrong.

        Rolling periodic hour labels only renames hours, so the spread of hour means is
        phase-invariant and every rotation returns the same number. The null collapses to
        a point and the p value is meaningless.
        """
        d = series(120, seed=5)
        tr = hv.plan.true_range(d["high"], d["low"], d["close"])
        e = d["epoch"].astype(np.int64)
        hours = (e // 3600) % 24
        vals = []
        for shift in (4, 8, 40, 96, 400):      # whole numbers of hours on a 4-bar/hour grid
            rolled = np.roll(hours, shift)
            means = np.array([np.mean(tr[rolled == h]) for h in range(24)])
            vals.append(float(np.std(means)))
        self.assertLess(max(vals) - min(vals), 1e-9,
                        "rotation should be degenerate here - that was the bug")


class TestPlantedEffect(unittest.TestCase):
    """A test that cannot see a real effect is worse than no test."""

    def test_finds_a_planted_hot_hour(self):
        d = series(120, seed=9, hot_hours=(3, 4, 5), hot_mult=2.5)
        r = hv.analyse(d["epoch"], d["high"], d["low"], d["close"], n_perm=400)
        self.assertLessEqual(r["range_test"]["p"], 0.05,
                             "a 2.5x planted hour effect was missed")
        hot = np.mean([r["range_by_hour"][h]["mean"] for h in (3, 4, 5)])
        cold = np.mean([r["range_by_hour"][h]["mean"] for h in (14, 15, 16)])
        self.assertGreater(hot, cold * 1.5)

    def test_finds_a_planted_effect_through_clustering(self):
        d = series(120, seed=4, hot_hours=(2, 3), hot_mult=3.0, cluster=0.8)
        r = hv.analyse(d["epoch"], d["high"], d["low"], d["close"], n_perm=400)
        self.assertLessEqual(r["range_test"]["p"], 0.05,
                             "clustering masked a real hour effect")


class TestSpikes(unittest.TestCase):
    def test_spike_share_is_small_on_a_normal_series(self):
        d = series(120, seed=11)
        r = hv.analyse(d["epoch"], d["high"], d["low"], d["close"], n_perm=200)
        self.assertLess(r["spike_share"], 0.05)

    def test_spike_rate_by_hour_sums_consistently(self):
        d = series(60, seed=2, hot_hours=(7,), hot_mult=4.0)
        r = hv.analyse(d["epoch"], d["high"], d["low"], d["close"], n_perm=200)
        # every hour cell should be present once per day
        self.assertEqual(r["spike_by_hour"][7]["n"], r["days"])
        self.assertGreater(r["spike_by_hour"][7]["mean"], 0.0)


class TestGuards(unittest.TestCase):
    def test_too_short_is_reported_not_guessed(self):
        d = series(5, bars_per_day=24, seed=1)
        r = hv.analyse(d["epoch"], d["high"], d["low"], d["close"], n_perm=50)
        self.assertFalse(r["range_test"]["enough"])
        self.assertIn("Too few to test", hv.verdict(r["range_test"], "x"))

    def test_report_renders_without_a_test_result(self):
        d = series(5, bars_per_day=24, seed=1)
        r = hv.analyse(d["epoch"], d["high"], d["low"], d["close"], n_perm=50)
        self.assertIn("hour", hv.format_report(r, "X", 900))

    def test_p_can_never_be_zero(self):
        """A permutation p of exactly 0 would overstate the evidence."""
        d = series(120, seed=9, hot_hours=(3, 4, 5), hot_mult=6.0)
        r = hv.analyse(d["epoch"], d["high"], d["low"], d["close"], n_perm=200)
        self.assertGreater(r["range_test"]["p"], 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
