import math
import os
import sys
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import predictability as pr  # noqa: E402

YEAR = 365.0 * 24 * 3600


def gbm(n=120000, vol=1.0, tick_sec=2.0, seed=1, start=1000.0):
    """Constant-volatility price martingale, which is how the volatility indices are specified."""
    per = vol * math.sqrt(tick_sec / YEAR)
    r = np.random.default_rng(seed).normal(-0.5 * per * per, per, n)
    return start * np.exp(np.cumsum(r))


def switching(n=120000, lo=0.3, hi=3.0, run=3000, tick_sec=2.0, seed=2, start=1000.0):
    """Volatility itself switches between two levels, as the switch families are described."""
    rng = np.random.default_rng(seed)
    blocks = np.repeat(np.where(np.arange(-(-n // run)) % 2 == 0, lo, hi), run)[:n]
    per = blocks * math.sqrt(tick_sec / YEAR)
    return start * np.exp(np.cumsum(rng.normal(0, 1, n) * per))


def boomish(n=150000, every=500, seed=3, start=6000.0):
    rng = np.random.default_rng(seed)
    sp = rng.random(n) < 1.0 / every
    r = np.where(sp, 0.003, -0.003 / every + rng.normal(0, 2e-6, n))
    return start * np.exp(np.cumsum(r))


def momentum(n=120000, phi=0.3, tick_sec=2.0, seed=4, start=1000.0):
    rng = np.random.default_rng(seed)
    e = rng.normal(0, 1.0 * math.sqrt(tick_sec / YEAR), n)
    r = np.zeros(n)
    for i in range(1, n):
        r[i] = phi * r[i - 1] + e[i]
    return start * np.exp(np.cumsum(r))


class Direction(unittest.TestCase):
    def test_a_martingale_shows_nothing(self):
        """Checked across seeds rather than trusting one: a single permutation test fires by chance sometimes."""
        hits = 0
        for seed in range(12):
            d = pr.direction_r2(pr.returns(gbm(seed=200 + seed)), sims=200)
            hits += d["significant"]
            self.assertLess(d["r2"], 0.002)
        self.assertLessEqual(hits, 1, f"{hits}/12 false positives: the test is not calibrated")

    def test_planted_autocorrelation_is_found(self):
        d = pr.direction_r2(pr.returns(momentum()), sims=200)
        self.assertLessEqual(d["p"], 0.01)
        self.assertGreater(d["r2"], 0.05)

    def test_the_null_scales_with_the_parameter_count(self):
        r = pr.returns(gbm(seed=9))
        few, many = pr.direction_r2(r, lags=2, sims=200), pr.direction_r2(r, lags=20, sims=200)
        self.assertGreater(many["null_95"], few["null_95"])

    def test_refuses_short_input(self):
        with self.assertRaises(ValueError):
            pr.direction_r2(np.zeros(500))


class VolatilityLevel(unittest.TestCase):
    def test_recovers_the_specified_volatility(self):
        for vol in (0.10, 1.00, 2.50):
            v = pr.vol_level(pr.returns(gbm(vol=vol, seed=11)), "R_100", published=vol)
            self.assertAlmostEqual(v["ratio"], 1.0, delta=0.02)

    def test_tick_interval_matters_and_is_taken_from_the_code(self):
        self.assertEqual(pr.tick_seconds("1HZ100V"), 1.0)
        self.assertEqual(pr.tick_seconds("R_100"), 2.0)
        p = gbm(vol=1.0, tick_sec=1.0, seed=12)
        right = pr.vol_level(pr.returns(p), "1HZ100V", published=1.0)
        wrong = pr.vol_level(pr.returns(p), "R_100", published=1.0)
        self.assertAlmostEqual(right["ratio"], 1.0, delta=0.02)
        # annualising 1-second ticks as if they were 2-second ticks understates volatility by root two
        self.assertAlmostEqual(wrong["ratio"], 1.0 / math.sqrt(2.0), delta=0.05)

    def test_uses_the_published_table_when_none_is_given(self):
        self.assertAlmostEqual(pr.vol_level(pr.returns(gbm(vol=1.0, seed=13)), "R_100")["published"], 1.0)


class VolatilityMemory(unittest.TestCase):
    def test_constant_volatility_has_no_memory(self):
        m = pr.vol_memory(pr.returns(gbm(seed=21)), sims=200)
        self.assertFalse(m["significant"])
        self.assertLess(m["r2"], 0.002)

    def test_switching_volatility_is_strongly_predictable(self):
        """The discriminator: direction stays unpredictable while the volatility LEVEL does not."""
        p = switching(seed=22)
        m = pr.vol_memory(pr.returns(p), sims=200)
        self.assertTrue(m["significant"])
        self.assertGreater(m["r2"], 0.05)
        self.assertFalse(pr.direction_r2(pr.returns(p), sims=200)["significant"])

    def test_the_trailing_average_cannot_see_the_point_it_predicts(self):
        r = pr.returns(gbm(40000, seed=23))
        q = r.copy()
        q[20000:] *= 50.0
        a = pr.vol_memory(r[:20000], sims=50)
        b = pr.vol_memory(q[:20000], sims=50)
        self.assertAlmostEqual(a["r2"], b["r2"], places=12)


class PValueFloor(unittest.TestCase):
    """The bug these tests found: a 0.01 threshold is unreachable below about 100 simulations."""

    def test_a_low_simulation_count_cannot_reach_a_fixed_threshold(self):
        self.assertGreater(1.0 / 61, 0.01)                      # 60 sims: the smallest p is 0.0164
        self.assertTrue(pr.significant(1.0 / 61, 60))           # and must still count as significant
        self.assertTrue(pr.significant(1.0 / 201, 200))
        self.assertFalse(pr.significant(0.05, 200))
        self.assertFalse(pr.significant(0.5, 60))

    def test_an_overwhelming_effect_is_found_at_any_simulation_count(self):
        r = pr.returns(switching(seed=24))
        for sims in (60, 200, 500):
            m = pr.vol_memory(r, sims=sims)
            self.assertGreater(m["r2"], 0.05)
            self.assertTrue(m["significant"], f"{sims} sims reported nothing on R2={m['r2']:.3f}")

    def test_the_floor_is_reported_so_it_is_visible(self):
        m = pr.vol_memory(pr.returns(gbm(seed=25)), sims=60)
        self.assertAlmostEqual(m["p_floor"], 1.0 / 61, places=9)
        self.assertIn("floor", pr.format_audit(pr.audit(gbm(seed=25), "R_100", sims=60)))


class RangeCalibration(unittest.TestCase):
    def test_coverage_lands_on_the_nominal_level(self):
        g = pr.range_calibration(gbm(vol=1.0, seed=31), "R_100", horizon=60)
        self.assertAlmostEqual(g["realised_coverage"], 0.95, delta=0.02)
        self.assertAlmostEqual(g["sd_ratio"], 1.0, delta=0.05)

    def test_a_wrong_published_volatility_shows_up_as_a_bad_ratio(self):
        g = pr.range_calibration(gbm(vol=2.0, seed=32), "R_100", horizon=60)   # really 200%, published 100%
        self.assertGreater(g["sd_ratio"], 1.7)
        self.assertLess(g["realised_coverage"], 0.85)

    def test_refuses_too_few_windows(self):
        with self.assertRaises(ValueError):
            pr.range_calibration(gbm(500, seed=33), "R_100", horizon=60)


class Events(unittest.TestCase):
    def test_rate_and_direction_match_the_specification(self):
        e = pr.event_profile(pr.returns(boomish(every=500, seed=41)), "BOOM500")
        self.assertAlmostEqual(e["rate_ratio"], 1.0, delta=0.15)
        self.assertAlmostEqual(e["direction_agreement"], 1.0, places=9)
        self.assertEqual(e["published_direction"], "up")

    def test_crash_is_expected_downward(self):
        p = boomish(every=500, seed=42)
        e = pr.event_profile(-pr.returns(p), "CRASH500")                        # mirrored
        self.assertAlmostEqual(e["direction_agreement"], 1.0, places=9)

    def test_a_symbol_with_no_published_rate_still_reports(self):
        e = pr.event_profile(pr.returns(gbm(seed=43)), "R_100")
        self.assertNotIn("published_every", e)
        self.assertGreater(e["measured_every"], 0)


class Honesty(unittest.TestCase):
    def test_only_distribution_properties_are_marked_as_convertible(self):
        yes = {k for k, (_, ok, _) in pr.CONVERTS.items() if ok}
        self.assertEqual(yes, {"vol_level", "vol_memory", "range"})
        for k in ("direction", "event_rate", "event_direction"):
            self.assertFalse(pr.CONVERTS[k][1], k)

    def test_report_states_why_a_known_distribution_is_not_an_edge(self):
        txt = pr.format_audit(pr.audit(gbm(seed=51), "R_100", sims=60))
        self.assertIn("DOES KNOWING IT MAKE MONEY?", txt)
        self.assertIn("centred on today's price", txt)
        self.assertIn("payoff.py", txt)

    def test_report_calls_out_clustering_when_it_is_there(self):
        txt = pr.format_audit(pr.audit(switching(seed=52), "1HZ100V", sims=60))
        self.assertIn("Volatility clusters here", txt)

    def test_report_covers_every_section_for_an_event_symbol(self):
        txt = pr.format_audit(pr.audit(boomish(seed=53), "BOOM500", sims=60))
        for s in ("DIRECTION", "VOLATILITY", "VOL MEMORY", "EVENTS"):
            self.assertIn(s, txt)


if __name__ == "__main__":
    unittest.main()
