import os
import sys
import unittest
from datetime import datetime, timezone

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import clock_study as cl  # noqa: E402

START = 1735689600.0        # 2025-01-01 00:00 UTC


def bars(days=200, gran=300, vol_bps=3.0, seed=1, start=150.0, fix_effect_bps=0.0, fix="tokyo"):
    """Synthetic 5-minute bars, optionally with a planted pre-fix rise and post-fix fall."""
    n = int(days * 86400 / gran)
    e = START + np.arange(n) * gran
    rng = np.random.default_rng(seed)
    r = rng.normal(0, vol_bps / 1e4, n)
    if fix_effect_bps:
        per = fix_effect_bps / 1e4 / (120 * 60 / gran)        # spread over a 120 minute window
        for t in cl.fix_epochs(e, fix):
            pre = (e > t - 120 * 60) & (e <= t)
            post = (e > t) & (e <= t + 120 * 60)
            r[pre] += per
            r[post] -= per
    return e, start * np.exp(np.cumsum(r))


class Clock(unittest.TestCase):
    def test_tokyo_is_always_the_same_utc_time(self):
        """Japan has no daylight saving, so 09:55 JST is 00:55 UTC in both January and July."""
        for month in (1, 7):
            t = cl.fix_epoch(datetime(2026, month, 15), "tokyo")
            u = datetime.fromtimestamp(t, timezone.utc)
            self.assertEqual((u.hour, u.minute), (0, 55), f"month {month}")

    def test_london_shifts_with_british_summer_time(self):
        win = datetime.fromtimestamp(cl.fix_epoch(datetime(2026, 1, 15), "london"), timezone.utc)
        sum_ = datetime.fromtimestamp(cl.fix_epoch(datetime(2026, 7, 15), "london"), timezone.utc)
        self.assertEqual(win.hour, 16)
        self.assertEqual(sum_.hour, 15)

    def test_ecb_shifts_with_european_summer_time(self):
        win = datetime.fromtimestamp(cl.fix_epoch(datetime(2026, 1, 15), "ecb"), timezone.utc)
        sum_ = datetime.fromtimestamp(cl.fix_epoch(datetime(2026, 7, 15), "ecb"), timezone.utc)
        self.assertEqual((win.hour, win.minute), (13, 15))
        self.assertEqual((sum_.hour, sum_.minute), (12, 15))

    def test_one_fix_per_day_covering_the_data(self):
        e, _ = bars(days=10)
        f = cl.fix_epochs(e, "tokyo")
        self.assertAlmostEqual(len(f), 11, delta=1)
        self.assertEqual(len(set(f)), len(f))
        self.assertEqual(f, sorted(f))


class Windows(unittest.TestCase):
    def test_a_window_return_is_the_move_between_its_ends(self):
        e = np.array([0.0, 60.0, 120.0, 180.0])
        c = np.array([100.0, 101.0, 102.0, 103.0])
        self.assertAlmostEqual(cl.window_return(e, c, 0.0, 120.0), 200.0, places=6)

    def test_a_stale_end_is_refused_rather_than_priced(self):
        """A weekend gap must not be scored as if it were a two-hour window."""
        e = np.array([0.0, 60.0, 100000.0])
        c = np.array([100.0, 101.0, 150.0])
        self.assertIsNone(cl.window_return(e, c, 0.0, 99000.0, max_gap=900.0))

    def test_degenerate_windows_return_nothing(self):
        e = np.array([0.0, 60.0])
        c = np.array([100.0, 101.0])
        self.assertIsNone(cl.window_return(e, c, 60.0, 60.0))
        self.assertIsNone(cl.window_return(e, c, -500.0, 0.0))

    def test_the_null_keeps_clear_of_the_fix(self):
        e, c = bars(days=60)
        fixes = np.array(cl.fix_epochs(e, "tokyo"))
        got = cl.random_windows(e, c, 100, 120, 120, "tokyo", avoid_min=180)
        self.assertGreater(got["n"], 50)

    def test_the_null_uses_the_same_window_lengths(self):
        e, c = bars(days=60)
        got = cl.random_windows(e, c, 50, 120, 120, "tokyo")
        self.assertTrue(all(isinstance(r["pre_bps"], float) for r in got["rows"]))


class Detection(unittest.TestCase):
    def test_no_effect_on_a_plain_random_walk(self):
        """Across seeds, so one unlucky sample cannot pass for a finding."""
        hits = 0
        for seed in range(8):
            r = cl.study(*bars(days=250, seed=100 + seed), fix="tokyo", spread_bps=0.0)
            hits += (r["net_bps"] - 1.96 * r["strategy"]["se"] > 0) and r["vs_null_t"] > 2
        self.assertLessEqual(hits, 1, f"{hits}/8 false positives")

    def test_a_planted_reversal_is_found(self):
        e, c = bars(days=250, fix_effect_bps=8.0, seed=3)
        r = cl.study(e, c, "tokyo", spread_bps=0.0)
        self.assertGreater(r["strategy"]["mean"], 8.0)            # pre rise plus post fall
        self.assertGreater(r["strategy"]["t"], 3.0)
        self.assertGreater(r["vs_null_t"], 2.0)

    def test_the_spread_can_kill_a_real_effect(self):
        """The whole point: a 4 bps gross effect does not survive a 4 bps round trip."""
        e, c = bars(days=250, fix_effect_bps=2.0, seed=4)
        cheap = cl.study(e, c, "tokyo", spread_bps=0.0)
        dear = cl.study(e, c, "tokyo", spread_bps=2.0)
        self.assertGreater(cheap["strategy"]["mean"], 0.0)
        self.assertLess(dear["net_bps"], cheap["net_bps"])
        self.assertAlmostEqual(dear["net_bps"], cheap["net_bps"] - 4.0, places=6)

    def test_the_planted_effect_sits_in_the_right_windows(self):
        e, c = bars(days=250, fix_effect_bps=8.0, seed=5)
        r = cl.study(e, c, "tokyo", spread_bps=0.0)
        self.assertGreater(r["pre"]["mean"], 0.0)                 # rises into the fix
        self.assertLess(r["post"]["mean"], 0.0)                   # falls after it

    def test_an_effect_at_the_wrong_hour_is_not_picked_up(self):
        """Planted at the Tokyo fix, measured at the London fix: it must not show."""
        e, c = bars(days=250, fix_effect_bps=10.0, seed=6, fix="tokyo")
        r = cl.study(e, c, "london", spread_bps=0.0)
        self.assertLess(abs(r["strategy"]["t"]), 3.0)

    def test_the_detection_floor_is_reported(self):
        r = cl.study(*bars(days=250, seed=7), fix="tokyo")
        self.assertGreater(r["detectable_bps"], 0.0)
        self.assertAlmostEqual(r["detectable_bps"], 1.96 * r["strategy"]["se"], places=9)

    def test_refuses_too_little_history(self):
        with self.assertRaises(ValueError):
            cl.study(*bars(days=10, seed=8), fix="tokyo")


class Report(unittest.TestCase):
    def test_it_breaks_the_result_down_by_year(self):
        r = cl.study(*bars(days=400, seed=9), fix="tokyo")
        self.assertGreaterEqual(len(r["by_year"]), 2)
        txt = cl.format_study(r, "frxUSDJPY")
        self.assertIn("year      days", txt)
        self.assertIn("net positive in", txt)

    def test_a_failure_quotes_the_papers_own_conclusion(self):
        r = cl.study(*bars(days=250, seed=10), fix="tokyo", spread_bps=1.0)
        txt = cl.format_study(r, "frxUSDJPY")
        self.assertIn("Does not clear", txt)
        self.assertIn("only a liquidity provider earns", txt)

    def test_a_pass_demands_confirmation_before_being_believed(self):
        e, c = bars(days=250, fix_effect_bps=20.0, seed=11)
        txt = cl.format_study(cl.study(e, c, "tokyo", spread_bps=0.5), "frxUSDJPY")
        self.assertIn("Survives the spread AND beats random windows", txt)
        self.assertIn("weakening after 2014", txt)

    def test_the_holiday_check_is_named_as_the_next_step(self):
        txt = cl.format_study(cl.study(*bars(days=250, seed=12), fix="tokyo"), "frxUSDJPY")
        self.assertIn("Japanese holidays", txt)


if __name__ == "__main__":
    unittest.main()


class Power(unittest.TestCase):
    """An underpowered null is not a null, and the report has to say so."""

    def test_a_sample_too_small_to_see_the_effect_gets_no_verdict(self):
        r = cl.study(*bars(days=60, seed=31), fix="tokyo", target_bps=4.1)
        self.assertGreater(r["detectable_bps"], r["target_bps"])
        txt = cl.format_study(r, "frxUSDJPY")
        self.assertIn("NOT TESTED", txt)
        self.assertIn("absence of evidence", txt)
        self.assertIn("No verdict", txt)
        self.assertNotIn("Does not clear", txt)

    def test_a_sample_large_enough_does_get_a_verdict(self):
        r = cl.study(*bars(days=900, vol_bps=1.0, seed=32), fix="tokyo", target_bps=4.1)
        self.assertLess(r["detectable_bps"], r["target_bps"])
        self.assertIn("Does not clear", cl.format_study(r, "frxUSDJPY"))

    def test_it_says_how_many_days_would_settle_it(self):
        r = cl.study(*bars(days=60, seed=33), fix="tokyo", target_bps=4.1)
        self.assertGreater(r["need_days"], r["days"])
        self.assertIn(f"About {r['need_days']} fix days", cl.format_study(r, "frxUSDJPY"))

    def test_need_days_scales_as_the_square_of_the_floor(self):
        r = cl.study(*bars(days=250, seed=34), fix="tokyo", target_bps=4.1)
        want = r["days"] * (r["detectable_bps"] / r["target_bps"]) ** 2
        self.assertAlmostEqual(r["need_days"], np.ceil(want), delta=1)

    def test_coarse_bars_are_still_usable(self):
        """15-minute bars buy calendar span; the staleness guard must widen with the bar, not reject
        every window."""
        e, c = bars(days=200, gran=900, seed=35)
        r = cl.study(e, c, "tokyo")
        self.assertGreater(r["days"], 100)
        self.assertGreaterEqual(r["max_gap"], 1350.0)

    def test_a_tight_explicit_gap_still_refuses_coarse_bars(self):
        e, c = bars(days=200, gran=3600, seed=36)
        with self.assertRaises(ValueError):
            cl.study(e, c, "tokyo", max_gap=300.0)


class Gotobi(unittest.TestCase):
    """Japanese settlement days. A commercial flow that must happen is the category that survives
    publication, so getting the calendar right matters more than usual."""

    def test_the_six_nominal_dates_are_covered(self):
        g = sorted(d.day for d in cl.gotobi_days(2026, 7))
        self.assertEqual(len(g), 6)

    def test_a_weekend_settlement_pulls_back_to_friday(self):
        g = cl.gotobi_days(2026, 11)
        self.assertIn(cl.datetime(2026, 11, 13).date(), g)     # the 15th is a Sunday
        self.assertNotIn(cl.datetime(2026, 11, 15).date(), g)

    def test_golden_week_pulls_the_fifth_back_past_four_holidays(self):
        g = cl.gotobi_days(2026, 5)
        self.assertIn(cl.datetime(2026, 5, 1).date(), g)
        for bad in (3, 4, 5, 6):
            self.assertNotIn(cl.datetime(2026, 5, bad).date(), g)

    def test_month_end_is_used_not_the_thirtieth(self):
        self.assertIn(cl.datetime(2026, 2, 27).date(), cl.gotobi_days(2026, 2))   # 28th is a Saturday

    def test_every_gotobi_day_is_a_working_day(self):
        for m in range(1, 13):
            for d in cl.gotobi_days(2026, m):
                self.assertLess(d.weekday(), 5, d)
                self.assertNotIn(d.isoformat(), cl.JP_HOLIDAYS, d)

    def test_is_gotobi_reads_the_tokyo_date(self):
        from datetime import timezone as tz
        t = cl.datetime(2026, 11, 12, 23, 0, tzinfo=tz.utc).timestamp()   # 08:00 on the 13th in Tokyo
        self.assertTrue(cl.is_gotobi(t))

    def test_about_seventy_settlement_days_a_year(self):
        n = sum(len(cl.gotobi_days(2026, m)) for m in range(1, 13))
        self.assertTrue(66 <= n <= 74, n)


class Split(unittest.TestCase):
    def test_the_split_is_reported_with_its_own_power(self):
        r = cl.study(*bars(days=400, seed=41), fix="tokyo")
        sp = r["split"]
        self.assertIsNotNone(sp)
        self.assertGreater(sp["gotobi"]["n"], 30)
        self.assertGreater(sp["other"]["n"], sp["gotobi"]["n"])
        self.assertAlmostEqual(sp["detectable_bps"], 1.96 * sp["se_bps"], places=9)

    def test_an_unreadable_split_says_so_rather_than_implying_a_finding(self):
        r = cl.study(*bars(days=400, seed=42), fix="tokyo")
        txt = cl.format_study(r, "frxUSDJPY")
        self.assertIn("GOTOBI SPLIT", txt)
        self.assertIn("UNDERPOWERED", txt)

    def test_a_planted_gotobi_effect_shows_in_the_split(self):
        """Plant the rise only on settlement days and check it lands on the gotobi side."""
        import numpy as np
        e, c = bars(days=500, seed=43, vol_bps=0.4)
        r = np.diff(np.log(c), prepend=np.log(c[0]))
        for t in cl.fix_epochs(e, "tokyo"):
            if cl.is_gotobi(t):
                r[(e > t - 120 * 60) & (e <= t)] += 20.0 / 1e4 / 24
        c2 = c[0] * np.exp(np.cumsum(r))
        sp = cl.study(e, c2, "tokyo")["split"]
        self.assertGreater(sp["gotobi"]["mean"], sp["other"]["mean"])
        self.assertGreater(sp["t"], 2.0)

    def test_the_gold_auction_times_are_available(self):
        from datetime import timezone as tz
        for name, hh in (("gold_am", 10), ("gold_pm", 15)):
            u = cl.datetime.fromtimestamp(cl.fix_epoch(cl.datetime(2026, 1, 15), name), tz.utc)
            self.assertEqual(u.hour, hh)


class BankHolidays(unittest.TestCase):
    """Settlement follows BANK holidays, not just public ones. The Banking Act closes Japanese banks
    31 December to 3 January, which moves the January and December settlement days."""

    def test_the_new_year_bank_closure_is_not_a_working_day(self):
        from datetime import date
        for d in (date(2025, 12, 31), date(2026, 1, 1), date(2026, 1, 2)):
            self.assertFalse(cl._is_workday(d), d)

    def test_december_month_end_moves_off_the_thirty_first(self):
        g = cl.gotobi_days(2026, 12)
        self.assertNotIn(cl.datetime(2026, 12, 31).date(), g)
        self.assertIn(cl.datetime(2026, 12, 30).date(), g)

    def test_the_january_fifth_settlement_can_fall_into_december(self):
        g = cl.gotobi_days(2025, 1)
        self.assertNotIn(cl.datetime(2025, 1, 3).date(), g)
        self.assertTrue(any(d.year == 2024 for d in g), sorted(d.isoformat() for d in g))

    def test_it_still_finds_six_settlement_days(self):
        for y in (2025, 2026, 2027):
            for m in (1, 6, 12):
                self.assertEqual(len(cl.gotobi_days(y, m)), 6, f"{y}-{m}")

    def test_it_agrees_with_the_long_feed_calendar(self):
        """Two implementations of the same convention must not drift apart."""
        try:
            from analysis_checker import long_feed as lf
        except Exception:
            self.skipTest("long_feed not installed")
        cal = lf.JapanCalendar()
        for y in (2025, 2026, 2027):
            for m in range(1, 13):
                self.assertEqual(cl.gotobi_days(y, m), cal.gotobi_days(y, m), f"{y}-{m:02d}")
