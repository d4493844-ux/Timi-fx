import itertools
import math
import os
import sys
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import contract_scan as cs, predictability as pr  # noqa: E402


def step_walk(n=80000, step=0.1, seed=7, start=7307.4):
    """Step Index as specified: every tick moves by exactly `step`, up or down with equal chance."""
    d = np.where(np.random.default_rng(seed).random(n) < 0.5, step, -step)
    return start + np.cumsum(d)


def diffusion(n=80000, seed=8, start=7307.4):
    return start * np.exp(np.cumsum(np.random.default_rng(seed).normal(0, 1e-5, n)))


class ReflectionPrinciple(unittest.TestCase):
    def test_matches_brute_force_over_every_path(self):
        """Enumerate all 2^n walks and count. The formula has to agree exactly, not approximately."""
        for n in range(1, 13):
            for k in range(1, n + 3):
                hit = 0
                for path in itertools.product((1, -1), repeat=n):
                    s = m = 0
                    for x in path:
                        s += x
                        m = max(m, s)
                    hit += m >= k
                self.assertAlmostEqual(cs.rw_reaches(n, k), hit / 2 ** n, places=12, msg=f"n={n} k={k}")

    def test_an_unreachable_barrier_is_exactly_zero(self):
        for n in (1, 10, 60, 300, 5000):
            self.assertEqual(cs.rw_reaches(n, n + 1), 0.0)
            self.assertEqual(cs.rw_reaches(n, n * 3), 0.0)

    def test_a_barrier_at_exactly_n_steps_needs_every_step_in_one_direction(self):
        for n in (1, 5, 20):
            self.assertAlmostEqual(cs.rw_reaches(n, n), 2.0 ** -n, places=12)

    def test_zero_barrier_is_certain_and_probabilities_fall_with_distance(self):
        self.assertEqual(cs.rw_reaches(100, 0), 1.0)
        p = [cs.rw_reaches(300, k) for k in (1, 5, 20, 60)]
        self.assertEqual(p, sorted(p, reverse=True))

    def test_the_normal_form_agrees_with_the_exact_one_at_the_handover(self):
        n = cs.EXACT_MAX_STEPS
        for k in (20, 40, 80):
            exact = cs.rw_reaches(n, k, exact_limit=n)
            approx = cs.rw_reaches(n, k, exact_limit=0)
            self.assertAlmostEqual(exact, approx, delta=0.02, msg=f"k={k}")

    def test_no_overflow_at_large_step_counts(self):
        for n in (1999, 2001, 50000):
            v = cs.rw_reaches(n, 40)
            self.assertTrue(0.0 <= v <= 1.0)
            self.assertTrue(math.isfinite(v))

    def test_ends_above_is_a_half_at_zero_and_exact_for_small_walks(self):
        self.assertAlmostEqual(cs.rw_ends_above(2, 0), 0.25, places=12)   # only ++ finishes above zero
        self.assertAlmostEqual(cs.rw_ends_above(3, 0), 0.5, places=12)
        self.assertAlmostEqual(cs.rw_ends_above(5000, 0), 0.5, delta=0.01)


class StepDetection(unittest.TestCase):
    def test_a_fixed_step_walk_is_recognised(self):
        d = pr.step_size(step_walk(step=0.1))
        self.assertTrue(d["deterministic"])
        self.assertAlmostEqual(d["step"], 0.1, places=9)
        self.assertGreater(d["share_at_step"], 0.99)

    def test_the_bps_figure_matches_the_measured_volatility(self):
        """stpRNG measured 0.1368 bps a tick; a 0.1 step at 7307 is 0.1368 bps. They must agree."""
        d = pr.step_size(step_walk(step=0.1, start=7307.4))
        self.assertAlmostEqual(d["step_bps"], 0.1 / 7307.4 * 1e4, delta=0.01)

    def test_a_diffusion_is_not_mistaken_for_a_step_process(self):
        self.assertFalse(pr.step_size(diffusion())["deterministic"])

    def test_too_little_data_is_refused_rather_than_guessed(self):
        self.assertFalse(pr.step_size([1.0, 1.1, 1.0])["deterministic"])


class ExactContracts(unittest.TestCase):
    STEP = 0.1 / 7307.4 * 1e4           # 0.1368 bps

    def test_the_furthest_possible_move_is_enforced(self):
        r = cs.exact_step_contract(self.STEP, 60, 10.0)
        self.assertTrue(r["impossible"])
        self.assertEqual(r["p_touch"], 0.0)
        self.assertEqual(r["p_no_touch"], 1.0)
        self.assertEqual(r["fair_payout_no_touch"], 1.0)
        self.assertAlmostEqual(r["max_reach_bps"], 60 * self.STEP, places=9)

    def test_a_reachable_barrier_prices_finitely(self):
        r = cs.exact_step_contract(self.STEP, 300, 1.0)
        self.assertFalse(r["impossible"])
        self.assertGreater(r["p_touch"], 0.5)
        self.assertLess(r["fair_payout_touch"], 3.0)

    def test_more_time_never_lowers_the_touch_probability(self):
        p = [cs.exact_step_contract(self.STEP, t, 5.0)["p_touch"] for t in (60, 300, 900, 1800)]
        self.assertEqual(p, sorted(p))

    def test_steps_needed_rounds_up_so_a_partial_step_cannot_cross(self):
        r = cs.exact_step_contract(1.0, 100, 10.5)
        self.assertEqual(r["steps_needed"], 11)

    def test_the_report_names_the_impossibilities_and_its_own_caveat(self):
        rows = []
        for t in (60, 300):
            for b in (1.0, 10.0, 50.0):
                r = cs.exact_step_contract(self.STEP, t, b)
                r.update({"ticks": t, "barrier_bps": b})
                rows.append(r)
        txt = cs.format_step(rows, self.STEP, "stpRNG")
        self.assertIn("IMPOSSIBLE", txt)
        self.assertIn("riskless profit", txt)
        self.assertIn("may well refuse to quote", txt)

    def test_astronomically_large_payouts_stay_readable(self):
        r = cs.exact_step_contract(self.STEP, 300, 25.0)
        r.update({"ticks": 300, "barrier_bps": 25.0})
        line = [x for x in cs.format_step([r], self.STEP, "x").splitlines() if x.strip().startswith("300")][0]
        self.assertLess(len(line), 120)
        self.assertIn("e+", line)


if __name__ == "__main__":
    unittest.main()
