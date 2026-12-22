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


def intraday(days=300, gran=3600, seed=1, vol_bps=18.0, east_bps=0.0, start=2000.0,
             east=(1, 8)):
    """Hourly bars with an optional drift planted only in the eastern hours."""
    n = days * (86400 // gran)
    e = START + np.arange(n) * gran
    rng = np.random.default_rng(seed)
    r = rng.normal(0, vol_bps / 1e4, n)
    if east_bps:
        h = (e // 3600 % 24).astype(int)
        m = (h >= east[0]) & (h < east[1])
        r[m] += east_bps / 1e4 / (east[1] - east[0])
        r[~m] -= east_bps / 1e4 / (24 - (east[1] - east[0]))
    return e, start * np.exp(np.cumsum(r))


class HourProfile(unittest.TestCase):
    def test_every_hour_gets_a_bucket_and_a_floor(self):
        prof = ss.hour_profile(*intraday(300, seed=20))
        self.assertEqual(len(prof["hours"]), 24)
        for v in prof["hours"].values():
            self.assertGreater(v["detectable_bps"], 0)
            self.assertAlmostEqual(v["detectable_bps"], 1.96 * v["se_bps"], places=9)

    def test_a_flat_series_shows_no_hat(self):
        prof = ss.hour_profile(*intraday(300, seed=21))
        c = ss.session_contrast(prof, range(1, 8), [h for h in range(24) if not 1 <= h < 8])
        self.assertLess(abs(c["t"]), 2.5)
        self.assertIn("No hat shape", ss.format_profile(prof, "XAUUSD"))

    def test_a_planted_hat_is_found_in_the_right_hours(self):
        prof = ss.hour_profile(*intraday(400, seed=22, east_bps=30.0))
        c = ss.session_contrast(prof, range(1, 8), [h for h in range(24) if not 1 <= h < 8])
        self.assertGreater(c["diff_bps"], 0)
        self.assertGreater(c["t"], 3.0)
        self.assertIn("A hat shape is present", ss.format_profile(prof, "XAUUSD"))

    def test_the_planted_hours_are_the_positive_ones(self):
        prof = ss.hour_profile(*intraday(400, seed=23, east_bps=40.0))
        east = [prof["hours"][h]["mean_bps"] for h in range(1, 8)]
        rest = [prof["hours"][h]["mean_bps"] for h in range(9, 24)]
        self.assertGreater(min(east), max(rest))

    def test_a_hat_planted_elsewhere_does_not_read_as_eastern(self):
        prof = ss.hour_profile(*intraday(400, seed=24, east_bps=30.0, east=(14, 20)))
        c = ss.session_contrast(prof, range(1, 8), [h for h in range(24) if not 1 <= h < 8])
        self.assertLess(c["t"], 0)

    def test_returns_across_a_market_closure_are_dropped(self):
        e, c = intraday(100, seed=25)
        keep = ~((e // 3600 % 24 >= 20) | (e // 3600 % 24 < 2))     # punch a nightly hole
        e2, c2 = e[keep], c[keep]
        prof = ss.hour_profile(e2, c2)
        self.assertNotIn(2, prof["hours"])          # the bar after the gap carries no usable return

    def test_too_little_data_is_refused(self):
        with self.assertRaises(ValueError):
            ss.hour_profile(np.arange(10) * 3600.0, np.full(10, 100.0))

    def test_the_contrast_adds_errors_in_quadrature(self):
        prof = ss.hour_profile(*intraday(300, seed=26))
        c = ss.session_contrast(prof, [1, 2], [10, 11])
        want = np.sqrt(sum(prof["hours"][h]["se_bps"] ** 2 for h in (1, 2, 10, 11)))
        self.assertAlmostEqual(c["se_bps"], want, places=9)

    def test_the_report_warns_that_one_hour_means_little(self):
        txt = ss.format_profile(ss.hour_profile(*intraday(300, seed=27)), "XAUUSD")
        self.assertIn("would by chance alone", txt)
        self.assertIn("run of neighbouring hours", txt)


class PooledContrast(unittest.TestCase):
    """Summing a block adds its standard errors in quadrature, so the floor grows with the number of
    hours in it. Pooling the observations tests the same claim about three times more sensitively."""

    def test_pooling_is_sharper_than_summing(self):
        prof = ss.hour_profile(*intraday(300, seed=30))
        east, rest = list(range(1, 8)), [h for h in range(24) if not 1 <= h < 8]
        summed = ss.session_contrast(prof, east, rest)
        pooled = ss.pooled_contrast(prof, east, rest)
        import math
        self.assertLess(pooled["detectable_bps"], summed["detectable_bps"] / math.sqrt(len(east)) / 1.3)

    def test_it_recovers_a_planted_per_hour_gap(self):
        prof = ss.hour_profile(*intraday(400, seed=31, east_bps=30.0))
        p = ss.pooled_contrast(prof, range(1, 8), [h for h in range(24) if not 1 <= h < 8])
        self.assertGreater(p["t"], 4.0)
        self.assertGreater(p["diff_bps"], 0)

    def test_it_stays_quiet_on_noise(self):
        hits = 0
        for seed in range(10):
            prof = ss.hour_profile(*intraday(300, seed=300 + seed))
            p = ss.pooled_contrast(prof, range(1, 8), [h for h in range(24) if not 1 <= h < 8])
            hits += abs(p["t"]) > 1.96
        self.assertLessEqual(hits, 2, f"{hits}/10 false positives")

    def test_both_tests_are_shown_whichever_way_it_lands(self):
        """Seed 32 lands marginally on the hat side, so this asserts the structure rather than a verdict."""
        for seed in (32, 35, 36):
            txt = ss.format_profile(ss.hour_profile(*intraday(300, seed=seed)), "XAUUSD")
            self.assertIn("PER HOUR, pooled", txt)
            self.assertIn("BLOCK TOTAL", txt)
            self.assertIn("pooled test", txt.lower())

    def test_it_counts_how_many_eastern_hours_agree(self):
        txt = ss.format_profile(ss.hour_profile(*intraday(400, seed=33, east_bps=40.0)), "XAUUSD")
        self.assertIn("point the same way", txt)

    def test_an_empty_block_is_refused(self):
        prof = ss.hour_profile(*intraday(300, seed=34))
        self.assertFalse(ss.pooled_contrast(prof, [], [1, 2]).get("ok", False))
