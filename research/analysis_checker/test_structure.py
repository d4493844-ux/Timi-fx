import math
import os
import sys
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import payoff as pf, structure_audit as st  # noqa: E402


def walk(n=200000, vol=1.0, drift_bps_per_tick=0.0, seed=1, start=1000.0):
    per = vol / math.sqrt(365 * 24 * 60 * 30)
    r = np.random.default_rng(seed).normal(drift_bps_per_tick / 1e4, per, n)
    return start * np.exp(np.cumsum(r))


def regime_series(n=200000, run=2000, drift_bps=0.5, seed=2, start=1000.0):
    """Alternating up-drift and down-drift blocks: zero drift overall, tradable drift inside each regime."""
    rng = np.random.default_rng(seed)
    sign = np.repeat(np.where(np.arange(-(-n // run)) % 2 == 0, 1.0, -1.0), run)[:n]
    r = rng.normal(0, 3e-5, n) + sign * drift_bps / 1e4
    return start * np.exp(np.cumsum(r))


def skew_steps(n=200000, p_big=0.1, small=0.1, big=0.9, seed=3, start=1000.0):
    """A step process: small up moves most ticks, rare large down moves, netting to zero by construction."""
    rng = np.random.default_rng(seed)
    big_n = rng.random(n) < p_big
    d = np.where(big_n, -big, small)
    return start + np.cumsum(d)


class BlockReturns(unittest.TestCase):
    def test_windows_do_not_overlap(self):
        p = np.arange(1.0, 1002.0)
        r = st.block_returns(p, 5)
        self.assertEqual(len(r), 200)
        self.assertAlmostEqual(r[0], (6 - 1) / 1, places=9)
        self.assertAlmostEqual(r[1], (11 - 6) / 6, places=9)

    def test_refuses_too_little_data(self):
        with self.assertRaises(ValueError):
            st.block_returns(np.arange(1.0, 50.0), 5)


class DriftTest(unittest.TestCase):
    def test_a_driftless_walk_is_closed(self):
        closed = 0
        for seed in range(8):
            d = st.drift_test(walk(seed=100 + seed), hold=5)
            closed += not d["drift_detected"]
            self.assertFalse(d["net_significant"])
        self.assertGreaterEqual(closed, 7)

    def test_a_planted_drift_is_found_at_the_right_size(self):
        d = st.drift_test(walk(drift_bps_per_tick=0.2, seed=7), hold=5, spread_bps=0.0)
        self.assertTrue(d["drift_detected"])
        self.assertAlmostEqual(d["gross_bps"], 1.0, delta=0.35)      # 0.2 bps x 5 ticks
        self.assertTrue(d["net_significant"])

    def test_a_drift_below_the_spread_is_not_called_tradable(self):
        d = st.drift_test(walk(drift_bps_per_tick=0.2, seed=7), hold=5, spread_bps=2.0)
        self.assertTrue(d["drift_detected"])
        self.assertFalse(d["net_significant"])                       # found, but it does not pay

    def test_the_detection_floor_is_reported(self):
        d = st.drift_test(walk(seed=9), hold=5)
        self.assertGreater(d["detectable_bps"], 0)
        self.assertAlmostEqual(d["detectable_bps"], 1.96 * d["se_bps"], places=9)


class Regimes(unittest.TestCase):
    def test_states_never_see_their_own_future(self):
        p = walk(40000, seed=11)
        k = 20000
        q = p.copy()
        q[k + 1:] *= np.exp(np.cumsum(np.random.default_rng(0).normal(0, 0.01, len(q) - k - 1)))
        a, b = st.states_from_past(p, 120), st.states_from_past(q, 120)
        self.assertTrue(np.array_equal(a[:k + 1], b[:k + 1], equal_nan=True))

    def test_states_take_all_three_values(self):
        s = st.states_from_past(walk(40000, seed=12), 120)
        self.assertEqual(set(np.unique(s[np.isfinite(s)])), {-1.0, 0.0, 1.0})

    def test_no_regime_found_in_a_plain_walk(self):
        r = st.regime_test(walk(120000, seed=13), sims=600)
        self.assertGreater(r["p"], 0.01)

    def test_a_planted_regime_is_found(self):
        r = st.regime_test(regime_series(seed=14), sims=600)
        self.assertLessEqual(r["p"], 0.01)
        up = r["per_state"].get(1, {}).get("mean_bps", 0.0)
        dn = r["per_state"].get(-1, {}).get("mean_bps", 0.0)
        self.assertGreater(up, dn)                                   # trailing up predicts forward up

    def test_overall_drift_can_be_zero_while_regimes_are_not(self):
        """The case the drift test alone would miss, which is why the regime test exists."""
        p = regime_series(seed=15)
        self.assertFalse(st.drift_test(p, hold=5)["net_significant"])
        self.assertLessEqual(st.regime_test(p, sims=600)["p"], 0.01)

    def test_refuses_too_few_windows(self):
        with self.assertRaises(ValueError):
            st.regime_test(walk(3000, seed=16), lookback=120, horizon=20, sims=50)


class StepShape(unittest.TestCase):
    def test_recovers_the_planted_probabilities_and_sizes(self):
        s = st.step_profile(skew_steps(p_big=0.1, small=0.1, big=0.9, seed=17))
        self.assertAlmostEqual(s["p_up"], 0.9, delta=0.02)
        self.assertAlmostEqual(s["p_down"], 0.1, delta=0.02)
        self.assertTrue(s["is_stepwise"])
        self.assertLessEqual(s["distinct_step_sizes"], 4)

    def test_a_balanced_skew_nets_to_zero(self):
        s = st.step_profile(skew_steps(p_big=0.1, small=0.1, big=0.9, seed=18))
        self.assertLess(abs(s["imbalance_bps"]), 3 * s["se_bps"])

    def test_an_unbalanced_skew_shows_a_drift(self):
        s = st.step_profile(skew_steps(p_big=0.1, small=0.1, big=0.5, seed=19))   # down side too small
        self.assertGreater(s["imbalance_bps"], 3 * s["se_bps"])

    def test_a_continuous_process_is_not_called_stepwise(self):
        self.assertFalse(st.step_profile(walk(40000, seed=20))["is_stepwise"])


class Verdicts(unittest.TestCase):
    def test_a_fair_family_is_closed(self):
        r = st.audit(walk(120000, seed=21), sims=400)
        self.assertTrue(r["verdict"].startswith("CLOSED"))
        self.assertIn("do not run indicator grids", st.format_audit(r, "X"))

    def test_a_real_drift_beating_the_spread_is_flagged(self):
        r = st.audit(walk(120000, drift_bps_per_tick=2.0, seed=22), hold=5, spread_bps=2.0, sims=400)
        self.assertEqual(r["verdict"], "DRIFT BEATS THE SPREAD")
        self.assertIn("a lead, not a finding", st.format_audit(r, "X"))

    def test_a_drift_smaller_than_the_spread_is_named_as_such(self):
        r = st.audit(walk(200000, drift_bps_per_tick=0.15, seed=23), hold=5, spread_bps=5.0, sims=400)
        self.assertIn("SMALLER THAN THE SPREAD", r["verdict"])

    def test_report_covers_all_three_sections(self):
        txt = st.format_audit(st.audit(walk(120000, seed=24), sims=300), "DSI10")
        for s in ("1. DRIFT", "2. REGIMES", "3. STEP SHAPE", "VERDICT"):
            self.assertIn(s, txt)


class Payoff(unittest.TestCase):
    def test_rise_is_always_below_a_half_and_falls_with_volatility(self):
        a, b = pf.prob_rise(0.1, 86400), pf.prob_rise(2.5, 86400)
        self.assertLess(a, 0.5)
        self.assertLess(b, a)
        self.assertAlmostEqual(pf.prob_rise(1.0, 0.0), 0.5, places=9)

    def test_the_asymmetry_matches_the_closed_form(self):
        for vol, dur in ((1.0, 86400), (0.5, 3600), (2.5, 300)):
            s = pf.sigma_sqrt_t(vol, dur)
            self.assertAlmostEqual(pf.prob_rise(vol, dur), pf.norm_cdf(-s / 2), places=12)

    def test_fair_payout_and_house_edge_are_consistent(self):
        for p in (0.3, 0.4896, 0.5, 0.7):
            self.assertAlmostEqual(pf.house_edge(p, pf.fair_payout(p)), 0.0, places=12)
            self.assertGreater(pf.house_edge(p, pf.fair_payout(p) * 0.95), 0.0)
            self.assertLess(pf.house_edge(p, pf.fair_payout(p) * 1.05), 0.0)

    def test_a_symmetric_payout_favours_the_fall_side(self):
        """The finding: if a broker quotes one payout for both sides of a long-dated high-volatility
        contract, the Fall side carries a smaller edge and can even turn positive."""
        p_rise = pf.prob_rise(2.5, 86400)
        rise = pf.house_edge(p_rise, 1.95)
        fall = pf.house_edge(1 - p_rise, 1.95)
        self.assertLess(fall, rise)
        self.assertLess(fall, 0.0)                      # negative house edge: in the buyer's favour

    def test_short_durations_are_a_coin_flip(self):
        self.assertAlmostEqual(pf.prob_rise(1.0, 10), 0.5, places=3)
        self.assertLess(abs(pf.prob_rise(1.0, 10) - 0.5) * 1e4, 2.0)      # under 2 bps of probability

    def test_touch_probability_bounds(self):
        self.assertLessEqual(pf.prob_touch(1.0, 3600, 0.5), 1.0)
        self.assertGreater(pf.prob_touch(1.0, 3600, 0.001), pf.prob_touch(1.0, 3600, 0.05))
        self.assertAlmostEqual(pf.prob_touch(1.0, 0.0, 0.01), 0.0, places=9)

    def test_stays_between_is_the_complement_of_touching_either_side(self):
        for b in (0.005, 0.02, 0.1):
            inside = pf.prob_stays_between(1.0, 3600, b)
            self.assertGreaterEqual(inside, 0.0)
            self.assertLessEqual(inside, 1.0)
            self.assertLessEqual(inside, 1.0 - pf.prob_touch(1.0, 3600, b) / 2 + 1e-9)

    def test_table_and_report_render(self):
        self.assertIn("P(rise)", pf.rise_fall_table())
        rows = [pf.assess(pf.prob_rise(1.0, 86400), 1.95, "R_100 Rise 1d")]
        self.assertIn("house edge", pf.format_assess(rows))
        good = [pf.assess(1 - pf.prob_rise(2.5, 86400), 1.95, "1HZ250V Fall 1d")]
        self.assertIn("MISPRICED IN YOUR FAVOUR", pf.format_assess(good))
        self.assertIn("more often a wrong input", pf.format_assess(good))


if __name__ == "__main__":
    unittest.main()
