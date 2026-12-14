"""Monte Carlo verification of every formula in loss_control.

These are not unit tests of the arithmetic - they check that the published closed forms
actually describe a simulated driftless walk. A transcription error in a formula would
pass a unit test and fail here.

Tolerances are 5%: the simulation moves in discrete steps, so a barrier is crossed with
overshoot and every measured quantity is biased slightly against its continuous-time
value. That bias is itself checked, in TestOvershoot.
"""
import math
import os
import sys
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import loss_control as lc  # noqa: E402

SIGMA = 0.25          # step sd; small next to the barriers so overshoot stays ~1.5%
PATHS = 20000
MAXSTEP = 60000


def walk(a, b, n=PATHS, sigma=SIGMA, seed=1, trail=None, move_at=None, max_steps=MAXSTEP):
    """Driftless walk to a stop at -a and a target at +b.

    trail:   trailing stop `trail` below the running peak, no fixed target
    move_at: move the stop to entry once this far in profit
    Returns realised P&L, steps taken, peak reached, and a censoring count.
    """
    rng = np.random.default_rng(seed)
    pos = np.zeros(n)
    peak = np.zeros(n)
    stop = np.full(n, -float(a))
    done = np.zeros(n, bool)
    pnl = np.zeros(n)
    steps = np.zeros(n, dtype=np.int64)
    for t in range(1, max_steps + 1):
        live = ~done
        k = int(live.sum())
        if k == 0:
            break
        pos[live] += rng.standard_normal(k) * sigma
        peak = np.maximum(peak, pos)
        if trail is not None:
            stop = np.where(done, stop, peak - trail)
        elif move_at is not None:
            stop = np.where(~done & (peak >= move_at), 0.0, stop)
        hit_s = live & (pos <= stop)
        pnl[hit_s] = stop[hit_s]
        fin = hit_s.copy()
        if b is not None:
            hit_t = live & ~hit_s & (pos >= b)
            pnl[hit_t] = b
            fin |= hit_t
        steps[fin] = t
        done |= fin
    return pnl[done], steps[done], peak[done], int((~done).sum())


class TestGamblersRuin(unittest.TestCase):
    """G3: P(target first) = a/(a+b), E[tau] = ab/sigma^2, sd = sqrt(ab)."""

    def test_one_to_one(self):
        a = b = 10.0
        pnl, steps, _, cens = walk(a, b, seed=2)
        self.assertEqual(cens, 0, "paths were censored; raise max_steps")
        st = lc.bracket_stats(a, b, SIGMA)
        self.assertAlmostEqual(float(np.mean(pnl > 0)), st["p_target"], delta=0.02)
        self.assertAlmostEqual(float(np.mean(steps)) / st["mean_hold_s"], 1.0, delta=0.05)
        self.assertAlmostEqual(float(np.std(pnl)) / st["sd"], 1.0, delta=0.05)

    def test_one_to_two_loses_more_often_for_the_same_loss_size(self):
        a, b = 10.0, 20.0
        pnl, steps, _, _ = walk(a, b, seed=3)
        st = lc.bracket_stats(a, b, SIGMA)
        self.assertAlmostEqual(float(np.mean(pnl > 0)), st["p_target"], delta=0.02)
        self.assertAlmostEqual(st["p_stop"], 2 / 3, places=6)
        self.assertAlmostEqual(float(np.mean(steps)) / st["mean_hold_s"], 1.0, delta=0.05)

    def test_two_to_one_wins_more_often_for_a_bigger_loss(self):
        a, b = 20.0, 10.0
        pnl, _, _, _ = walk(a, b, seed=4)
        st = lc.bracket_stats(a, b, SIGMA)
        self.assertAlmostEqual(float(np.mean(pnl > 0)), st["p_target"], delta=0.02)
        self.assertAlmostEqual(st["p_stop"], 1 / 3, places=6)

    def test_expectancy_is_zero_for_every_ratio(self):
        """The central claim: no bracket changes the average."""
        for a, b, seed in ((10.0, 10.0, 5), (10.0, 20.0, 6), (20.0, 10.0, 7)):
            pnl, _, _, _ = walk(a, b, seed=seed)
            se = float(np.std(pnl)) / np.sqrt(len(pnl))
            self.assertLess(abs(float(np.mean(pnl))), 3 * se,
                            f"{a}:{b} showed expectancy beyond 3 standard errors")


class TestReflection(unittest.TestCase):
    """G4: P(max adverse >= m) = 2(1 - Phi(m / sigma_T))."""

    def test_touch_probabilities_match(self):
        n, T = 40000, 2000
        rng = np.random.default_rng(11)
        paths = np.cumsum(rng.standard_normal((n, T)) * SIGMA, axis=1)
        worst = -paths.min(axis=1)
        sT = SIGMA * np.sqrt(T)
        for p_want in (0.50, 0.25, 0.10):
            m = sT * lc.NormalDist().inv_cdf(1 - p_want / 2)
            got = float(np.mean(worst >= m))
            self.assertAlmostEqual(got, p_want, delta=0.02,
                                   msg=f"wanted {p_want:.0%} touched, got {got:.1%}")

    def test_disaster_stop_round_trips_through_touch_prob(self):
        price, vol, hz = 6500.0, 0.75, 3600.0
        m = lc.disaster_stop(price, vol, hz, 0.10)
        self.assertAlmostEqual(lc.touch_prob(m, price, vol, hz), 0.10, places=6)

    def test_the_published_multipliers(self):
        price, vol, hz = 1000.0, 1.0, 3600.0
        s = lc.sigma_price(price, vol, hz)
        for p, mult in ((0.50, 0.674), (0.25, 1.150), (0.10, 1.645)):
            self.assertAlmostEqual(lc.disaster_stop(price, vol, hz, p) / s, mult, places=3)


class TestBreakeven(unittest.TestCase):
    """G5: a = b, k = a/2 gives one third each, sd 0.82a."""

    def test_split_is_one_third_each(self):
        a = b = 10.0
        pnl, _, _, _ = walk(a, b, move_at=a / 2, seed=8)
        st = lc.breakeven_stats(a, b, a / 2)
        self.assertAlmostEqual(float(np.mean(pnl < -1e-9)), st["p_loss"], delta=0.02)
        self.assertAlmostEqual(float(np.mean(np.abs(pnl) < 1e-9)), st["p_scratch"], delta=0.03)
        self.assertAlmostEqual(float(np.mean(pnl > 1e-9)), st["p_win"], delta=0.02)
        for v in (st["p_loss"], st["p_scratch"], st["p_win"]):
            self.assertAlmostEqual(v, 1 / 3, places=6)

    def test_it_lowers_variance_without_lowering_the_mean(self):
        a = b = 10.0
        plain = lc.bracket_stats(a, b, SIGMA)
        be = lc.breakeven_stats(a, b, a / 2)
        self.assertLess(be["sd"], plain["sd"])
        self.assertAlmostEqual(be["sd"] / a, math.sqrt(2 / 3), places=6)
        self.assertAlmostEqual(be["expectancy"], 0.0, places=9)
        self.assertEqual(be["loss_size"], plain["loss_size"])


class TestTrailing(unittest.TestCase):
    """G6: the peak before a trailing stop is exponential with mean d."""

    def test_loss_frequency_and_spread(self):
        d = 10.0
        pnl, steps, peak, cens = walk(d, None, trail=d, seed=9, max_steps=MAXSTEP)
        self.assertEqual(cens, 0)
        st = lc.trailing_stats(d, SIGMA)
        self.assertAlmostEqual(float(np.mean(pnl < 0)), st["p_loss"], delta=0.03)
        self.assertAlmostEqual(float(np.std(pnl)) / st["sd"], 1.0, delta=0.05)
        self.assertAlmostEqual(float(np.mean(peak)) / d, 1.0, delta=0.05)

    def test_worst_loss_is_capped_at_the_trail(self):
        d = 10.0
        pnl, _, _, _ = walk(d, None, trail=d, seed=10)
        self.assertGreaterEqual(float(pnl.min()), -d * 1.1)

    def test_same_shape_numbers_as_a_bracket_at_the_same_distance(self):
        d = 10.0
        br = lc.bracket_stats(d, d, SIGMA)
        tr = lc.trailing_stats(d, SIGMA)
        self.assertAlmostEqual(tr["sd"] / br["sd"], 1.0, places=6)
        self.assertAlmostEqual(tr["mean_hold_s"] / br["mean_hold_s"], 1.0, places=6)
        self.assertGreater(tr["p_loss"], br["p_stop"], "trailing should lose MORE often")


class TestOvershoot(unittest.TestCase):
    """G8: a barrier checked once per tick is crossed by about 0.5826 tick sd."""

    def test_measured_overshoot_matches_the_constant(self):
        n, a = 40000, 12.0
        rng = np.random.default_rng(12)
        pos = np.zeros(n)
        over = np.full(n, np.nan)
        done = np.zeros(n, bool)
        for _ in range(40000):
            live = ~done
            if not live.any():
                break
            pos[live] += rng.standard_normal(int(live.sum())) * SIGMA
            hit = live & (pos <= -a)
            over[hit] = -a - pos[hit]
            done |= hit
        self.assertAlmostEqual(float(np.nanmean(over)) / SIGMA, lc.BGK, delta=0.05)


class TestDrawdownAndRuin(unittest.TestCase):
    def test_expected_max_drawdown_constant(self):
        n, T = 20000, 2000
        rng = np.random.default_rng(13)
        paths = np.cumsum(rng.standard_normal((n, T)) * SIGMA, axis=1)
        dd = float(np.mean(np.maximum.accumulate(paths, axis=1).max(axis=1)
                           - paths[np.arange(n), paths.argmin(axis=1)] * 0))
        run = np.maximum.accumulate(paths, axis=1) - paths
        self.assertAlmostEqual(float(np.mean(run.max(axis=1))) / (SIGMA * np.sqrt(T)),
                               lc.EXP_MAX_DD, delta=0.08)

    def test_drawdown_grows_as_the_square_root_of_trade_count(self):
        a = lc.expected_max_drawdown(0.01, 1.0, 100)["from_noise"]
        b = lc.expected_max_drawdown(0.01, 1.0, 400)["from_noise"]
        self.assertAlmostEqual(b / a, 2.0, places=6)

    def test_the_published_example(self):
        """1% risk, 400 trades: about 25% from noise."""
        d = lc.expected_max_drawdown(0.01, 1.0, 400)
        self.assertAlmostEqual(d["from_noise"], 0.25, delta=0.01)

    def test_growth_drag_matches_the_published_example(self):
        g = lc.growth_drag(0.01, 0.05, 1.0)
        self.assertAlmostEqual(g["growth_per_trade"], -0.00055, places=6)
        self.assertAlmostEqual(g["trades_to_halve"], 1260.0, delta=10)

    def test_longest_run(self):
        self.assertAlmostEqual(lc.longest_losing_run(200, 0.5), 6.64, delta=0.1)
        self.assertAlmostEqual(lc.longest_losing_run(1000, 0.5), 8.97, delta=0.1)
        self.assertAlmostEqual(lc.longest_losing_run(200, 2 / 3), 10.4, delta=0.2)

    def test_simulated_streaks_match(self):
        rng = np.random.default_rng(14)
        longest = []
        for _ in range(400):
            losses = rng.random(200) < 0.5
            best = cur = 0
            for v in losses:
                cur = cur + 1 if v else 0
                best = max(best, cur)
            longest.append(best)
        self.assertAlmostEqual(float(np.mean(longest)), lc.longest_losing_run(200, 0.5),
                               delta=1.0)


class TestCostAndSizing(unittest.TestCase):
    def test_cost_in_r_and_the_twenty_spread_rule(self):
        self.assertAlmostEqual(lc.cost_in_r(10.0, 1.0), 0.10, places=9)
        self.assertAlmostEqual(lc.cost_in_r(40.0, 1.0), 0.025, places=9)
        self.assertTrue(lc.cost_ok(20.0, 1.0, 0.05))
        self.assertFalse(lc.cost_ok(19.0, 1.0, 0.05))
        self.assertAlmostEqual(lc.min_stop_for_cost(1.0, 0.05), 20.0, places=9)

    def test_floor_sizing_shrinks_to_zero_at_the_floor(self):
        for eq, want in ((10000, 2000 * 0.01), (8000, 0.0), (7000, 0.0)):
            got = lc.position_size(eq, 8000, 0.01, 10.0, 0.0, 1.0)["budget"]
            self.assertAlmostEqual(got, max(want, 0.0), places=9)

    def test_gap_allowance_shrinks_the_position(self):
        no_gap = lc.position_size(10000, 0, 0.01, 10.0, 0.0, 1.0)["lots"]
        gapped = lc.position_size(10000, 0, 0.01, 10.0, 10.0, 1.0)["lots"]
        self.assertAlmostEqual(gapped, no_gap / 2, places=9)


class TestSpikes(unittest.TestCase):
    def test_published_spike_table(self):
        for mins, want in ((1, 0.113), (5, 0.452), (15, 0.835), (60, 0.999)):
            self.assertAlmostEqual(lc.spike_prob_minutes(500, mins), want, delta=0.002)
        for mins, want in ((1, 0.058), (5, 0.259), (15, 0.594), (60, 0.973)):
            self.assertAlmostEqual(lc.spike_prob_minutes(1000, mins), want, delta=0.002)

    def test_simulated_arrivals_match(self):
        rng = np.random.default_rng(15)
        for mean_ticks, n in ((500, 180), (1000, 300)):
            hit = (rng.random((20000, n)) < 1 / mean_ticks).any(axis=1)
            self.assertAlmostEqual(float(np.mean(hit)),
                                   lc.spike_prob(mean_ticks, n), delta=0.01)

    def test_which_side_the_spike_breaks(self):
        self.assertFalse(lc.spike_exposed("boom500", "buy"))
        self.assertTrue(lc.spike_exposed("boom500", "sell"))
        self.assertTrue(lc.spike_exposed("crash500", "buy"))
        self.assertFalse(lc.spike_exposed("crash1000", "sell"))
        self.assertTrue(lc.spike_exposed("jump75", "buy"))
        self.assertTrue(lc.spike_exposed("jump75", "sell"))
        self.assertFalse(lc.spike_exposed("R_100", "buy"))
        self.assertIsNone(lc.spike_exposed("boom500", "maybe"))


class TestVolatilityTable(unittest.TestCase):
    """G2: the published per-horizon figures, as percentages of price."""

    def test_matches_the_published_table(self):
        for vol, want in ((0.10, {60: 0.0138, 300: 0.0308, 900: 0.0534, 3600: 0.1068}),
                          (0.75, {60: 0.1035, 300: 0.2313, 900: 0.4007, 3600: 0.8013}),
                          (1.00, {60: 0.1379, 300: 0.3084, 900: 0.5342, 3600: 1.0684})):
            for secs, pct in want.items():
                got = lc.sigma_price(100.0, vol, secs)
                self.assertAlmostEqual(got, pct, delta=0.0002,
                                       msg=f"vol {vol} at {secs}s")

    def test_bracket_recovers_the_requested_hold(self):
        for ratio in (0.5, 1.0, 2.0):
            br = lc.bracket(6500, 0.75, 900, ratio)
            st = lc.bracket_stats(br["stop"], br["target"], br["sigma_s"])
            self.assertAlmostEqual(st["mean_hold_s"], 900.0, delta=1e-6)

    def test_the_published_r75_example(self):
        """R_75 at 15 minutes: 1:1 gives 0.40% of price, 1:2 gives 0.28% and 0.57%."""
        p = 1000.0
        one = lc.bracket(p, 0.75, 900, 1.0)
        two = lc.bracket(p, 0.75, 900, 2.0)
        self.assertAlmostEqual(one["stop"] / p * 100, 0.40, delta=0.01)
        self.assertAlmostEqual(two["stop"] / p * 100, 0.28, delta=0.01)
        self.assertAlmostEqual(two["target"] / p * 100, 0.57, delta=0.01)


class TestGuards(unittest.TestCase):
    def test_bad_inputs_raise_rather_than_returning_nonsense(self):
        with self.assertRaises(ValueError):
            lc.bracket(6500, 0.75, 0)
        with self.assertRaises(ValueError):
            lc.bracket_stats(0, 10, 1)
        with self.assertRaises(ValueError):
            lc.breakeven_stats(10, 10, 10)
        with self.assertRaises(ValueError):
            lc.trailing_stats(0, 1)
        with self.assertRaises(ValueError):
            lc.disaster_stop(6500, 0.75, 900, 1.5)

    def test_every_design_exposes_the_same_keys(self):
        """The bug this caught: the breakeven row had p_loss where the table read p_stop."""
        designs = lc.compare_designs(6500, 0.75, 900, 1.3)
        need = {"stop", "target", "p_stop", "p_target", "loss_size", "sd",
                "cost_r", "streak_200"}
        for name, st in designs.items():
            missing = need - set(st)
            self.assertFalse(missing, f"{name} is missing {missing}")

    def test_report_renders(self):
        out = lc.format_report(6500, 0.75, 900, 1.3, "boom500", "sell", 500)
        self.assertIn("EXPOSED", out)
        self.assertIn("bracket 1:1", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
