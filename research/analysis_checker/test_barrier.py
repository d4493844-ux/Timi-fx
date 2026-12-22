import os
import sys
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import barrier_pricing as bp  # noqa: E402


def gauss_ticks(n=200000, sd_bps=10.0, seed=1):
    return np.random.default_rng(seed).normal(0, sd_bps / 1e4, n)


class Formulas(unittest.TestCase):
    def test_continuous_matches_the_published_table(self):
        """The document's continuous column, recomputed."""
        for n, k, want in ((5, 0.5, 0.823), (5, 1.0, 0.655), (5, 2.0, 0.371),
                           (5, 3.0, 0.180), (10, 1.0, 0.752), (10, 3.0, 0.343)):
            self.assertAlmostEqual(bp.continuous_touch(n, k), want, places=2, msg=f"{n}t {k}sd")

    def test_the_barrier_shift_lowers_the_price(self):
        for n in (5, 10, 20):
            for k in (0.5, 1.0, 3.0):
                self.assertLess(bp.bgk_touch(n, k), bp.continuous_touch(n, k))

    def test_the_gap_shrinks_as_the_duration_grows(self):
        """Discrete monitoring matters less the more often you look."""
        gaps = [bp.continuous_touch(n, 1.0) - bp.bgk_touch(n, 1.0) for n in (5, 20, 100, 1000)]
        self.assertTrue(all(a > b for a, b in zip(gaps, gaps[1:])), gaps)

    def test_a_probability_never_exceeds_one(self):
        self.assertLessEqual(bp.continuous_touch(1000, 0.01), 1.0)


class Simulation(unittest.TestCase):
    def test_the_simulation_agrees_with_the_barrier_shift(self):
        """Independent check: a resampled Gaussian walk should land near BGK, within about a point."""
        r = gauss_ticks()
        for n in (5, 10):
            got = bp.one_sided_discrete(r, n, [1.0, 3.0], sims=200000, seed=3)
            for k in (1.0, 3.0):
                # the reflection principle 2*Phi(-k/sqrt(n)) is ALREADY the single-barrier probability,
                # so the simulation is compared with it directly, not halved
                self.assertAlmostEqual(got[k], bp.bgk_touch(n, k), delta=0.02, msg=f"{n}t {k}sd")

    def test_discrete_is_below_continuous_everywhere(self):
        r = gauss_ticks()
        got = bp.one_sided_discrete(r, 5, [0.5, 1.0, 2.0], sims=100000)
        for k, v in got.items():
            self.assertLess(v, bp.continuous_touch(5, k))

    def test_a_nearer_barrier_is_touched_more_often(self):
        got = bp.one_sided_discrete(gauss_ticks(), 10, [0.5, 1.0, 2.0, 3.0], sims=100000)
        vals = [got[k] for k in (0.5, 1.0, 2.0, 3.0)]
        self.assertTrue(all(a > b for a, b in zip(vals, vals[1:])), vals)

    def test_the_tick_distribution_changes_the_answer(self):
        """Why fair value is resampled from real ticks rather than assumed Gaussian. The direction is not
        the obvious one: a fat-tailed sample also has a larger sample standard deviation, and the barrier
        is set in units of it, so the barrier moves further out as the tails get fatter."""
        rng = np.random.default_rng(7)
        thin = rng.normal(0, 1e-3, 200000)
        fat = rng.standard_t(3, 200000) * 1e-3 / np.sqrt(3.0)
        a = bp.one_sided_discrete(thin, 5, [3.0], sims=120000, seed=2)[3.0]
        b = bp.one_sided_discrete(fat, 5, [3.0], sims=120000, seed=2)[3.0]
        self.assertGreater(abs(b - a), 0.01, "the two distributions should not price alike")

    def test_counting_the_entry_tick_raises_the_touch_rate(self):
        r = gauss_ticks()
        off = bp.discrete_touch(r, 5, [1.0], sims=80000, include_entry=False)[1.0]
        on = bp.discrete_touch(r, 5, [1.0], sims=80000, include_entry=True)[1.0]
        self.assertGreaterEqual(on, off)

    def test_too_few_ticks_is_refused(self):
        with self.assertRaises(ValueError):
            bp.tick_returns(np.linspace(100, 101, 50))


class Statistics(unittest.TestCase):
    def test_the_family_bar_rises_with_the_number_of_cells(self):
        self.assertGreater(bp.bonferroni_z(190), bp.bonferroni_z(10))
        self.assertAlmostEqual(bp.bonferroni_z(190, 0.05), 3.47, delta=0.05)

    def test_an_edge_is_measured_against_simulation_error(self):
        c = bp.cell_edge(fair_touch=0.40, ask=0.50, sims=200000, side="NOTOUCH")
        self.assertAlmostEqual(c["edge"], 0.10, places=9)
        self.assertGreater(c["z"], 50)

    def test_a_tiny_edge_does_not_clear(self):
        c = bp.cell_edge(fair_touch=0.4000, ask=0.5999, sims=200000, side="NOTOUCH")
        self.assertLess(c["z"], bp.bonferroni_z(190))

    def test_the_implied_probability_is_the_ask_at_unit_payout(self):
        self.assertAlmostEqual(bp.implied_prob(0.4321, 1.0), 0.4321, places=9)


class Report(unittest.TestCase):
    def _rows(self, ask_near, side="NOTOUCH"):
        """A no-touch ask is 1 - P(touch) under whichever model priced it."""
        out = []
        for n in (5, 10):
            for k in (1.0, 3.0):
                cont, disc = bp.continuous_touch(n, k), bp.bgk_touch(n, k)
                p = cont if ask_near == "cont" else disc
                ask = (1.0 - p) if side == "NOTOUCH" else p
                row = {"n": n, "k": k, "cont": cont, "disc": disc}
                row.update(bp.cell_edge(disc, ask, 200000, side))
                out.append(row)
        return out

    def test_a_continuous_priced_no_touch_shows_a_POSITIVE_edge(self):
        """The bug this caught: measuring the one-touch edge returns the finding with its sign flipped."""
        for r in self._rows("cont", "NOTOUCH"):
            self.assertGreater(r["edge"], 0.0, f"{r['n']}t {r['k']}sd")

    def test_the_two_sides_are_mirror_images(self):
        a = bp.cell_edge(0.4791, 0.3453, 200000, "NOTOUCH")
        b = bp.cell_edge(0.4791, 0.6547, 200000, "ONETOUCH")
        self.assertAlmostEqual(a["edge"], -b["edge"], places=9)
        self.assertGreater(a["edge"], 0)

    def test_a_no_touch_fair_value_is_one_minus_the_touch(self):
        c = bp.cell_edge(0.30, 0.5, 200000, "NOTOUCH")
        self.assertAlmostEqual(c["fair"], 0.70, places=9)

    def test_pricing_near_the_continuous_formula_is_called_out(self):
        txt = bp.format_scan("R_100", self._rows("cont"), 10.0, 4)
        self.assertIn("what a continuous pricing model looks like", txt)

    def test_pricing_the_lattice_is_reported_as_no_edge(self):
        txt = bp.format_scan("R_100", self._rows("disc"), 10.0, 4)
        self.assertIn("prices the lattice it built", txt)
        self.assertIn("not Deriv's mistake to collect", txt)

    def test_the_manifest_error_clause_is_flagged_when_a_cell_wins(self):
        txt = bp.format_scan("R_100", self._rows("cont"), 10.0, 4)
        self.assertIn("manifest pricing error", txt)

    def test_nothing_quoted_says_nothing_was_tested(self):
        rows = [{"n": 5, "k": 1.0, "cont": 0.6, "disc": 0.5, "ask": None, "why": "refused"}]
        txt = bp.format_scan("R_100", rows, 10.0, 1)
        self.assertIn("was not tested", txt)

    def test_the_family_bar_is_printed(self):
        self.assertIn("needs z >", bp.format_scan("R_100", self._rows("disc"), 10.0, 190))


if __name__ == "__main__":
    unittest.main()


class RoundingBias(unittest.TestCase):
    """Deriv rounds a barrier offset to two decimals. Pricing the barrier we asked for against a quote for
    the barrier it used is a bias, not a rounding detail."""

    def test_the_same_path_set_prices_any_barrier(self):
        r = gauss_ticks()
        sd = float(r.std(ddof=1))
        hi = bp.path_maxima(r, 10, sims=120000, seed=4)
        batch = bp.one_sided_discrete(r, 10, [1.0, 2.0], sims=120000, seed=4)
        for k in (1.0, 2.0):
            self.assertAlmostEqual(bp.touch_at(hi, k, sd), batch[k], places=12)

    def test_a_shifted_barrier_gives_a_different_fair_value(self):
        r = gauss_ticks()
        sd = float(r.std(ddof=1))
        hi = bp.path_maxima(r, 10, sims=200000, seed=4)
        self.assertGreater(bp.touch_at(hi, 0.95, sd), bp.touch_at(hi, 1.05, sd))

    def test_mispricing_the_rounding_would_manufacture_an_edge(self):
        """Asked for 1.00 sd, priced at 1.10: using the 1.00 fair value against the 1.10 quote invents
        points of edge out of nothing."""
        r = gauss_ticks()
        sd = float(r.std(ddof=1))
        hi = bp.path_maxima(r, 10, sims=200000, seed=4)
        asked, used = bp.touch_at(hi, 1.00, sd), bp.touch_at(hi, 1.10, sd)
        wrong = bp.cell_edge(asked, 1.0 - used, 200000, "NOTOUCH")["edge"]
        right = bp.cell_edge(used, 1.0 - used, 200000, "NOTOUCH")["edge"]
        self.assertAlmostEqual(right, 0.0, places=9)
        self.assertGreater(abs(wrong), 0.01)


class NothingQuoted(unittest.TestCase):
    def test_a_format_refusal_is_not_reported_as_an_answer(self):
        rows = [{"n": 5, "k": 1.0, "k_used": 1.0, "cont": 0.6, "disc": 0.5, "ask": None,
                 "why": "ContractBuyValidationError: The barrier offset can not have more than 2.0 decimals"}]
        txt = bp.format_scan("R_100", rows, 2.5, 1)
        self.assertIn("bug in the", txt)
        self.assertIn("have not been tested", txt)

    def test_the_minimum_barrier_distance_is_located(self):
        rows = [{"n": 10, "k": 0.5, "k_used": 0.52, "cont": 0.87, "disc": 0.72, "ask": None,
                 "why": "ContractBuyValidationError: Barrier must be at least [plural,_1,%d pip,%d pips]"}]
        txt = bp.format_scan("R_100", rows, 2.5, 1)
        self.assertIn("0.52 tick sd", txt)
        self.assertIn("bites hardest exactly where", txt)
