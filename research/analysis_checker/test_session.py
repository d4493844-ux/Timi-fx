import os
import sys
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import session_study as ss  # noqa: E402

START = 1104537600.0        # 2005-01-01
DAY = 86400.0


def days(n=2500, seed=1, on_bps=0.0, day_bps=0.0, vol_bps=90.0, start=40.0):
    """Daily bars with a chosen overnight and day drift. vol is split between the two legs."""
    rng = np.random.default_rng(seed)
    on = rng.normal(on_bps / 1e4, vol_bps / 1e4 / np.sqrt(2), n)
    dy = rng.normal(day_bps / 1e4, vol_bps / 1e4 / np.sqrt(2), n)
    close = np.empty(n)
    open_ = np.empty(n)
    prev = start
    for i in range(n):
        open_[i] = prev * (1 + on[i])
        close[i] = open_[i] * (1 + dy[i])
        prev = close[i]
    return START + np.arange(n) * DAY, open_, close


class Split(unittest.TestCase):
    def test_the_two_legs_compound_to_the_whole_day(self):
        e, o, c = days(300, seed=2, on_bps=5.0, day_bps=-3.0)
        s = ss.split_sessions(e, o, c)
        whole = c[1:] / c[:-1] - 1.0
        np.testing.assert_allclose(s["total"], whole, atol=1e-12)

    def test_the_first_bar_is_dropped_having_no_prior_close(self):
        e, o, c = days(50, seed=3)
        self.assertEqual(ss.split_sessions(e, o, c)["n"], 49)

    def test_overnight_is_close_to_open_not_open_to_open(self):
        e = np.array([0.0, DAY, 2 * DAY])
        o = np.array([10.0, 11.0, 14.0])
        c = np.array([12.0, 13.0, 15.0])
        s = ss.split_sessions(e, o, c)
        self.assertAlmostEqual(s["overnight"][0], 11.0 / 12.0 - 1.0, places=12)
        self.assertAlmostEqual(s["day"][0], 13.0 / 11.0 - 1.0, places=12)

    def test_unsorted_input_is_sorted(self):
        e, o, c = days(100, seed=4)
        k = np.array([2, 0, 1] + list(range(3, 100)))
        a = ss.split_sessions(e, o, c)
        b = ss.split_sessions(e[k], o[k], c[k])
        np.testing.assert_allclose(a["overnight"], b["overnight"], atol=1e-12)

    def test_too_little_data_is_refused(self):
        with self.assertRaises(ValueError):
            ss.split_sessions(np.array([0.0]), np.array([1.0]), np.array([1.0]))


class Legs(unittest.TestCase):
    def test_a_planted_split_is_recovered(self):
        e, o, c = days(2500, seed=5, on_bps=6.0, day_bps=-4.0, vol_bps=40.0)
        r = ss.study(e, o, c, cost_bps=0.0)
        # tolerance is 3 standard errors of the fixture, not a round number
        tol = 3 * r["overnight"]["se_bps"]
        self.assertAlmostEqual(r["overnight"]["mean_bps"], 6.0, delta=tol)
        self.assertAlmostEqual(r["day"]["mean_bps"], -4.0, delta=3 * r["day"]["se_bps"])
        self.assertGreater(r["paired"]["t"], 3.0)

    def test_no_split_on_a_random_walk(self):
        hits = 0
        for seed in range(10):
            r = ss.study(*days(2500, seed=50 + seed), cost_bps=0.0)
            hits += abs(r["paired"]["t"]) > 1.96
        self.assertLessEqual(hits, 2, f"{hits}/10 false positives")

    def test_the_detection_floor_is_reported(self):
        r = ss.study(*days(2500, seed=6), cost_bps=0.0)
        self.assertGreater(r["overnight"]["detectable_bps"], 0)


class Costs(unittest.TestCase):
    """The arithmetic that decides this: daily trading pays the spread 252 times, holding pays it once."""

    def test_holding_is_charged_once_and_daily_trading_every_day(self):
        e, o, c = days(2520, seed=7, on_bps=4.0, day_bps=0.0)
        r = ss.study(e, o, c, cost_bps=3.0)
        self.assertGreater(r["overnight_gross_pct"] - r["overnight_pct"], 5.0)
        self.assertLess(abs(r["hold_pct"] - ss.compound(
            ss.split_sessions(e, o, c)["total"], 0.0, 0.0)), 0.2)

    def test_the_cost_drag_is_a_year_of_round_trips(self):
        r = ss.study(*days(2520, seed=8), cost_bps=3.0)
        self.assertAlmostEqual(r["cost_drag_pct"], (1 - (1 - 3e-4) ** 252) * 100, places=6)
        self.assertAlmostEqual(r["cost_drag_pct"], 7.28, delta=0.3)

    def test_capturing_the_same_return_in_fewer_hours_is_not_an_edge(self):
        """All of the drift overnight, none in the day: overnight-only earns the same gross as holding
        and still loses to it, because it paid 252 round trips to get there."""
        e, o, c = days(2520, seed=9, on_bps=5.0, day_bps=0.0)
        r = ss.study(e, o, c, cost_bps=3.0)
        self.assertLess(r["overnight_pct"], r["hold_pct"])
        self.assertIn("is not an edge", ss.format_study(r, "GLD"))

    def test_a_day_leg_worse_than_the_spread_is_called_shortable(self):
        e, o, c = days(2520, seed=10, on_bps=0.0, day_bps=-25.0, vol_bps=40.0)
        r = ss.study(e, o, c, cost_bps=3.0)
        self.assertIn("can be shorted on its own", ss.format_study(r, "GLD"))

    def test_a_merely_flat_day_leg_is_not(self):
        e, o, c = days(2520, seed=11, on_bps=5.0, day_bps=0.0)
        r = ss.study(e, o, c, cost_bps=3.0)
        txt = ss.format_study(r, "GLD")
        self.assertIn("nothing to short", txt)
        self.assertNotIn("can be shorted on its own", txt)

    def test_a_big_enough_overnight_edge_does_beat_holding(self):
        e, o, c = days(2520, seed=12, on_bps=10.0, day_bps=-10.0, vol_bps=40.0)
        r = ss.study(e, o, c, cost_bps=1.0)
        self.assertGreater(r["overnight_pct"], r["hold_pct"])
        self.assertIn("beats buy and hold after costs", ss.format_study(r, "GLD"))


class Report(unittest.TestCase):
    def test_it_breaks_down_by_year(self):
        r = ss.study(*days(2500, seed=13), cost_bps=3.0)
        self.assertGreaterEqual(len(r["by_year"]), 5)
        txt = ss.format_study(r, "GLD")
        self.assertIn("day leg negative in", txt)
        self.assertIn("AFTER COSTS, AGAINST BUY AND HOLD", txt)

    def test_thin_years_are_left_out_of_the_table(self):
        r = ss.study(*days(300, seed=14), cost_bps=3.0)
        self.assertTrue(all(v["n"] >= 20 for v in r["by_year"].values()))


if __name__ == "__main__":
    unittest.main()
