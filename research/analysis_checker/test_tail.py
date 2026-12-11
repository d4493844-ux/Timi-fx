import os
import sys
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import drift_watch as dw, risk_governor as rg, tail_bound as tb  # noqa: E402


def gpd_sample(xi, scale, n, seed=1):
    """Inverse-CDF draw from a generalized Pareto, so the tests need no scipy."""
    u = np.random.default_rng(seed).random(n)
    return scale * (np.power(1 - u, -xi) - 1) / xi if abs(xi) > 1e-9 else -scale * np.log(1 - u)


def boom_prices(n=120000, every=500, seed=3, spike=0.05, vol=4e-5):
    """Boom-like: a slow drift down, and an up spike with probability 1/every per tick."""
    rng = np.random.default_rng(seed)
    sp = rng.random(n) < 1.0 / every
    r = np.where(sp, spike + rng.normal(0, spike / 12, n), -spike / every + rng.normal(0, vol, n))
    return 6000 * np.exp(np.cumsum(r))


class AdverseMoves(unittest.TestCase):
    def test_direction_and_sign(self):
        p = np.array([100.0, 101.0, 99.0, 100.0])
        s = tb.adverse_moves(p, 1, "short")
        self.assertAlmostEqual(s[0], 100.0, places=6)          # 100 -> 101 hurts a short by 1%
        self.assertEqual(s[1], 0.0)                            # 101 -> 99 helps a short
        l = tb.adverse_moves(p, 1, "long")
        self.assertEqual(l[0], 0.0)
        self.assertAlmostEqual(l[1], (101 - 99) / 101 * 1e4, places=6)
        self.assertTrue((s >= 0).all() and (l >= 0).all())

    def test_horizon_takes_the_worst_in_the_window(self):
        p = np.array([100.0, 100.5, 102.0, 100.0, 100.0])
        self.assertAlmostEqual(tb.adverse_moves(p, 3, "short")[0], 200.0, places=6)
        self.assertGreaterEqual(tb.adverse_moves(p, 3, "short")[0], tb.adverse_moves(p, 1, "short")[0])

    def test_no_lookahead_in_volatility(self):
        p = boom_prices(3000, seed=9)
        v = tb.realized_vol(p, 60)
        q = p.copy()
        q[1500:] *= 3.0
        self.assertTrue(np.allclose(v[:1500], tb.realized_vol(q, 60)[:1500], equal_nan=True))

    def test_rejects_tiny_input(self):
        with self.assertRaises(ValueError):
            tb.adverse_moves([100.0, 101.0], 5)


class Gpd(unittest.TestCase):
    def test_fit_recovers_shape_and_scale(self):
        for xi_t in (-0.3, -0.05, 0.0, 0.2, 0.4):
            y = gpd_sample(xi_t, 2.0, 4000, seed=11)
            xi, sg = tb._gpd_fit(y)
            self.assertAlmostEqual(xi, xi_t, delta=0.08)
            self.assertAlmostEqual(sg, 2.0, delta=0.25)

    def test_quantile_formula_matches_closed_form(self):
        # with zeta = 1 the POT quantile is just the GPD quantile above u
        q = tb._gpd_quantile(0.0, 0.5, 2.0, 1.0, 0.99)
        self.assertAlmostEqual(q, (2.0 / 0.5) * (0.01 ** -0.5 - 1), places=8)
        q0 = tb._gpd_quantile(0.0, 0.0, 2.0, 1.0, 0.99)
        self.assertAlmostEqual(q0, 2.0 * np.log(100.0), places=6)
        self.assertTrue(np.isnan(tb._gpd_quantile(5.0, 0.2, 1.0, 0.01, 0.95)))   # inside the body

    def test_needs_enough_exceedances(self):
        with self.assertRaises(ValueError):
            tb._gpd_fit(np.array([1.0, 2.0, 3.0]))


class Conformal(unittest.TestCase):
    def test_coverage_is_achieved_on_exchangeable_data(self):
        rng = np.random.default_rng(5)
        miss = 0
        trials = 600
        for _ in range(trials):
            x = rng.lognormal(0, 1, 400)
            b = tb.conformal_bound(x, 0.9)["bound_bps"]
            miss += rng.lognormal(0, 1) > b
        self.assertLess(miss / trials, 0.14)                 # nominal 10%, allowing sampling noise

    def test_never_exceeds_what_was_seen(self):
        x = np.abs(np.random.default_rng(2).normal(0, 1, 500))
        for cov in (0.5, 0.9, 0.99):
            self.assertLessEqual(tb.conformal_bound(x, cov)["bound_bps"], x.max())

    def test_unreachable_coverage_is_reported_not_faked(self):
        r = tb.conformal_bound(np.arange(100.0), 0.999)
        self.assertFalse(r["reachable"])
        self.assertEqual(r["bound_bps"], float("inf"))
        self.assertIn("999", r["note"])

    def test_bucketed_tracks_the_feature(self):
        rng = np.random.default_rng(4)
        vol = rng.uniform(1, 10, 6000)
        s = np.abs(rng.normal(0, 1, 6000)) * vol
        r = tb.bucketed_conformal(s, vol, 0.95, 3)
        b = [x["bound_bps"] for x in r["buckets"]]
        self.assertEqual(len(b), 3)
        self.assertLess(b[0], b[-1])                         # high-volatility bucket gets a wider bound
        self.assertAlmostEqual(r["worst_bucket_bps"], max(b), places=9)


class Evt(unittest.TestCase):
    def test_threshold_is_counted_from_the_top_not_from_a_percentile(self):
        s = tb.adverse_moves(boom_prices(), 1, "short")
        self.assertGreater((s == 0).mean(), 0.9)             # the point mass that broke the first version
        u = tb.pick_threshold(s, 300)
        self.assertGreater(u, 0.0)
        self.assertAlmostEqual((s > u).sum(), 300, delta=120)

    def test_can_exceed_the_observed_maximum(self):
        y = gpd_sample(0.45, 5.0, 8000, seed=13)
        r = tb.evt_bound(y, 0.99999, sims=0, stability=False)
        self.assertGreater(r["bound_bps"], y.max())
        self.assertFalse(r["tail_bounded"])

    def test_detects_a_bounded_tail(self):
        y = np.random.default_rng(6).uniform(0, 50, 8000)    # hard ceiling at 50
        r = tb.evt_bound(y, 0.9999, sims=0, stability=False)
        self.assertTrue(r["tail_bounded"])
        self.assertAlmostEqual(r["hard_ceiling_bps"], 50.0, delta=6.0)

    def test_confidence_interval_brackets_the_point_estimate(self):
        y = gpd_sample(0.2, 3.0, 6000, seed=17)
        r = tb.evt_bound(y, 0.999, sims=150)
        self.assertLessEqual(r["ci_low"], r["bound_bps"] * 1.15)
        self.assertGreaterEqual(r["ci_high"], r["bound_bps"] * 0.85)
        self.assertGreater(r["boot_ok"], 100)

    def test_stability_scan_goes_to_higher_thresholds_and_passes_on_clean_data(self):
        y = gpd_sample(0.25, 4.0, 12000, seed=19)
        r = tb.evt_bound(y, 0.999, sims=0)
        n = [k for k, _, _ in r["threshold_scan"]]
        self.assertEqual(n, sorted(n, reverse=True))         # fewer exceedances each step, never more
        self.assertTrue(r["stable"])
        self.assertLess(r["threshold_spread"], 1.5)

    def test_refuses_too_little_data(self):
        with self.assertRaises(ValueError):
            tb.evt_bound(np.arange(50.0))


class QuantileReg(unittest.TestCase):
    def test_pinball_fit_hits_its_target_rate(self):
        rng = np.random.default_rng(8)
        x = rng.uniform(0, 10, 4000)
        y = 2 * x + rng.normal(0, 1, 4000)
        for tau in (0.5, 0.9):
            w = tb.quantile_regression(x.reshape(-1, 1), y, tau)
            self.assertAlmostEqual(float((y <= w[0] + w[1] * x).mean()), tau, delta=0.05)
            self.assertAlmostEqual(w[1], 2.0, delta=0.3)

    def test_bound_widens_with_volatility_and_skips_the_zeros(self):
        s = tb.adverse_moves(boom_prices(), 1, "short")
        vol = tb.realized_vol(boom_prices(), 60)[:len(s)]
        r = tb.quantile_bound(s, vol, 0.99)
        self.assertLess(r["adverse_rate"], 0.2)
        self.assertLessEqual(r["n"], int((s > 0).sum()))
        self.assertGreater(r["bound_at_high_vol_bps"], 0.0)
        self.assertAlmostEqual(r["hit_rate"], 0.99, delta=0.05)


class Combined(unittest.TestCase):
    def setUp(self):
        self.p = boom_prices()
        self.s = tb.adverse_moves(self.p, 1, "short")
        self.r = tb.combined_bound(self.p, 1, "short", sims=80)

    def test_recommends_the_largest_candidate(self):
        self.assertEqual(self.r["recommended_bps"], max(self.r["candidates_bps"].values()))
        self.assertGreaterEqual(len(self.r["candidates_bps"]), 3)

    def test_conformal_matches_the_true_quantile(self):
        self.assertAlmostEqual(self.r["conformal"]["bound_bps"],
                               float(np.quantile(self.s, 0.999)), delta=abs(float(np.quantile(self.s, 0.999))) * 0.05)

    def test_bound_is_in_the_right_region(self):
        self.assertGreater(self.r["recommended_bps"], float(np.quantile(self.s, 0.999)) * 0.8)
        self.assertLess(self.r["recommended_bps"], self.s.max() * 4)

    def test_report_states_its_assumptions(self):
        txt = tb.format_bound(self.r, "BOOM500")
        self.assertIn("RECOMMENDED BOUND", txt)
        self.assertIn("exchangeable", txt)
        self.assertIn("Threshold scan", txt)

    def test_point_mass_warning_fires_at_low_coverage(self):
        r = tb.combined_bound(self.p, 1, "short", coverage=0.5, sims=0)
        self.assertTrue(r["coverage_in_point_mass"])
        self.assertIn("WARNING", tb.format_bound(r))


class ConditionalAndFilters(unittest.TestCase):
    @staticmethod
    def boom_like(n=80000, every=452, ceiling=31.0, seed=11):
        """His measured BOOM500 shape: adverse on about 0.22% of ticks, spike size bounded near `ceiling`."""
        rng = np.random.default_rng(seed)
        sp = rng.random(n) < 1.0 / every
        size = np.clip(rng.beta(2.2, 1.6, n) * ceiling, 0.2, ceiling)
        r = np.where(sp, size / 1e4, -(1.0 / every) * np.mean(size) / 1e4 + rng.normal(0, 1e-7, n))
        return 6048 * np.exp(np.cumsum(r))

    def test_conditional_bound_is_about_the_spike_not_the_quiet_ticks(self):
        s = tb.adverse_moves(self.boom_like(), 1, "short")
        c = tb.conditional_bound(s, 0.99, sims=60)
        uncond = tb.conformal_bound(s, 0.999)["bound_bps"]
        self.assertLess(c["adverse_rate"], 0.01)
        self.assertGreater(c["conformal"]["bound_bps"], uncond)     # the quiet ticks drag the unconditional down
        self.assertLessEqual(c["conformal"]["bound_bps"], c["observed_max"] + 1e-9)

    def test_conditional_refuses_when_there_are_almost_no_spikes(self):
        r = tb.conditional_bound(np.r_[np.zeros(5000), np.array([3.0, 9.0])], 0.99)
        self.assertIn("note", r)
        self.assertNotIn("conformal", r)

    def test_vacuous_stability_scan_is_untested_not_stable(self):
        """When the threshold floor clamps every scan to one fit, stability must come back as None."""
        s = tb.adverse_moves(self.boom_like(n=30000), 1, "short")
        pos = s[s > 0]
        r = tb.evt_bound(pos, 0.99, target_exceed=len(pos), sims=0, min_n=50)
        self.assertIn(r.get("stable"), (None, True, False))
        if r["distinct_fits"] < 2:
            self.assertIsNone(r["stable"])
            self.assertTrue(np.isnan(r["threshold_spread"]))

    def test_scan_never_reports_duplicate_fits(self):
        y = gpd_sample(0.2, 3.0, 9000, seed=29)
        r = tb.evt_bound(y, 0.999, sims=0)
        n = [k for k, _, _ in r["threshold_scan"]]
        self.assertEqual(len(n), len(set(n)))

    def test_quantile_regression_with_a_backwards_slope_is_excluded(self):
        r = tb.combined_bound(self.boom_like(), 1, "short", sims=40)
        q = r["quantile"]
        if q["n"] < 300 or q["slope_per_vol_bps"] < 0:
            self.assertIn("quantile_rejected", r)
            self.assertNotIn("quantile at high vol", r["candidates_bps"])

    def test_point_mass_bounds_are_kept_out_of_the_candidates(self):
        p = self.boom_like()
        r = tb.combined_bound(p, 1, "short", coverage=0.9, sims=40)
        self.assertTrue(r["coverage_in_point_mass"])
        self.assertNotIn("conformal", r["candidates_bps"])
        self.assertNotIn("bucketed conformal", r["candidates_bps"])
        self.assertIn("recommended_bps", r)                      # the conditional view still answers

    def test_recommendation_lands_near_the_true_ceiling(self):
        r = tb.combined_bound(self.boom_like(ceiling=31.0), 1, "short", sims=80)
        self.assertGreater(r["recommended_bps"], 25.0)
        self.assertLess(r["recommended_bps"], 45.0)
        self.assertIn("CANDIDATES", tb.format_bound(r))
        self.assertIn("GIVEN A SPIKE HITS YOU", tb.format_bound(r))


class GovernorWiring(unittest.TestCase):
    def test_safety_of_one_uses_the_bound_as_given(self):
        self.assertAlmostEqual(rg.max_exposure(0.01, 200.0, safety=1.0), 0.5, places=9)
        self.assertAlmostEqual(rg.max_exposure(0.01, 100.0, safety=2.0), 0.5, places=9)

    def test_report_labels_the_no_multiple_case(self):
        net = np.full(300, -0.00016)
        self.assertIn("no extra multiple", rg.report(net, "BOOM500", 20, 614.0, trades=200, sims=60, safety=1.0))
        self.assertIn("2x)", rg.report(net, "BOOM500", 20, 60.0, trades=200, sims=60, safety=2.0))


class DriftWatch(unittest.TestCase):
    def test_no_change_is_reported_as_stable(self):
        """False-alarm rate across many unchanged series, rather than trusting one lucky seed."""
        alarms = 0
        for seed in range(40):
            r = dw.check(boom_prices(40000, seed=400 + seed), sims=400)
            alarms += any(r[k]["p"] <= 0.01 for k in ("spike_rate", "volatility", "spike_size"))
        self.assertLessEqual(alarms, 5, f"{alarms}/40 false alarms: the tests are not calibrated")

    def test_an_unchanged_series_reads_as_stable(self):
        r = dw.check(boom_prices(60000, seed=31), sims=600)
        self.assertIn("No parameter changed", dw.format_check(r))

    def test_one_yardstick_is_used_for_both_windows(self):
        """A volatility change must not move the spike threshold, or it hides a rate change."""
        a = boom_prices(30000, every=500, seed=40, vol=4e-5)
        b = boom_prices(30000, every=500, seed=41, vol=2.0e-4) * (a[-1] / 6000)
        r = dw.check(np.r_[a, b], sims=600)
        self.assertLess(r["volatility"]["p"], 0.01)          # the volatility change is found
        self.assertGreater(r["spike_rate"]["p"], 0.01)       # and does not fake a rate change

    def test_halved_spike_rate_is_caught_given_enough_spikes(self):
        a = boom_prices(60000, every=500, seed=22)                  # about 120 baseline spikes
        b = boom_prices(60000, every=1000, seed=23) * (a[-1] / 6000)
        r = dw.check(np.r_[a, b], sims=600)
        self.assertGreaterEqual(r["baseline_spikes"], r["spikes_needed_2x"])
        self.assertLess(r["spike_rate"]["p"], 0.01)
        self.assertIn("ACTION", dw.format_check(r))

    def test_too_few_spikes_is_called_underpowered_not_stable(self):
        a = boom_prices(12000, every=500, seed=50)                  # about 24 baseline spikes
        b = boom_prices(12000, every=1000, seed=51) * (a[-1] / 6000)
        r = dw.check(np.r_[a, b], sims=400)
        self.assertLess(r["baseline_spikes"], r["spikes_needed_2x"])
        self.assertIn("UNDERPOWERED", dw.format_check(r))

    def test_spikes_needed_scales_the_right_way(self):
        self.assertGreater(dw.spikes_needed(1.5), dw.spikes_needed(3.0))
        self.assertEqual(dw.spikes_needed(1.0), 0)
        self.assertAlmostEqual(dw.spikes_needed(2.0), 65, delta=12)

    def test_doubled_volatility_is_caught(self):
        a = boom_prices(30000, seed=24, vol=4e-5)
        b = boom_prices(30000, seed=25, vol=1.2e-4) * (a[-1] / 6000)
        r = dw.check(np.r_[a, b], sims=600)
        self.assertLess(r["volatility"]["p"], 0.01)
        self.assertGreater(r["volatility"]["ratio"], 2.0)

    def test_bigger_spikes_are_caught(self):
        a = boom_prices(30000, seed=26, spike=0.05)
        b = boom_prices(30000, seed=27, spike=0.12) * (a[-1] / 6000)
        r = dw.check(np.r_[a, b], sims=600)
        self.assertLess(r["spike_size"]["p"], 0.01)

    def test_rate_test_arithmetic(self):
        same = dw.rate_test(100, 50000, 100, 50000, 4000)
        self.assertGreater(same["p"], 0.5)
        diff = dw.rate_test(200, 50000, 50, 50000, 4000)
        self.assertLess(diff["p"], 0.01)
        self.assertAlmostEqual(same["every1"], 500.0, places=6)
        self.assertTrue(np.isnan(dw.rate_test(0, 10, 0, 10)["p"]))

    def test_spike_threshold_is_not_moved_by_the_spikes(self):
        r = dw.tick_returns(boom_prices(40000, seed=28))
        self.assertAlmostEqual(dw.spike_mask(r).mean(), 1 / 500.0, delta=0.004)

    def test_refuses_short_history(self):
        with self.assertRaises(ValueError):
            dw.check(boom_prices(1000))


if __name__ == "__main__":
    unittest.main()
