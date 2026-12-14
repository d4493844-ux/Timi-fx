import os
import sys
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import plan  # noqa: E402

START = 1735689600.0


def bars(closes, wick=0.0, gran=60):
    c = np.asarray(closes, float)
    o = np.concatenate([[c[0]], c[:-1]])
    return {"epoch": START + np.arange(len(c)) * gran, "open": o,
            "high": np.maximum(o, c) + wick, "low": np.minimum(o, c) - wick, "close": c}


def walk(n=20000, seed=1, start=1000.0, vol=10.0, gran=60):
    r = np.random.default_rng(seed).normal(0, vol / 1e4, n)
    return bars(start * np.exp(np.cumsum(r)), wick=0.0, gran=gran)


class Breakeven(unittest.TestCase):
    """p*R - (1-p) - c = 0  ->  p = (1+c)/(1+R)"""

    def test_the_textbook_values(self):
        self.assertAlmostEqual(plan.breakeven_win_rate(3, 0.0), 0.25, places=9)
        self.assertAlmostEqual(plan.breakeven_win_rate(1, 0.0), 0.50, places=9)
        self.assertAlmostEqual(plan.breakeven_win_rate(2, 0.1), 1.1 / 3, places=9)

    def test_cost_raises_the_bar(self):
        self.assertGreater(plan.breakeven_win_rate(2, 0.2), plan.breakeven_win_rate(2, 0.0))


class OneTrade(unittest.TestCase):
    def test_entry_is_the_next_bar_open_not_the_signal_close(self):
        d = bars([100, 100, 105, 110])
        t = plan.run_plan(d["open"], d["high"], d["low"], d["close"],
                          i=1, side=1, stop_d=50, t1_d=4, t2_d=None, time_bars=5, spread=0)
        self.assertAlmostEqual(t["entry"], d["open"][2], places=9)

    def test_a_target_hit_pays_the_reward_ratio(self):
        d = bars([100, 100, 104, 104])
        t = plan.run_plan(d["open"], d["high"], d["low"], d["close"],
                          i=1, side=1, stop_d=1, t1_d=2, t2_d=None, time_bars=5, spread=0)
        self.assertEqual(t["why"], "target1")
        self.assertAlmostEqual(t["R"], 2.0, places=6)

    def test_a_stop_hit_loses_exactly_one_R(self):
        d = bars([100, 100, 96, 96])
        t = plan.run_plan(d["open"], d["high"], d["low"], d["close"],
                          i=1, side=1, stop_d=2, t1_d=4, t2_d=None, time_bars=5, spread=0)
        self.assertEqual(t["why"], "stop")
        self.assertAlmostEqual(t["R"], -1.0, places=6)

    def test_an_ambiguous_bar_counts_as_a_stop(self):
        """One bar containing both barriers does not say which came first. Assuming the
        good one is how a backtest invents money."""
        d = {"epoch": START + np.arange(3) * 60.0,
             "open":  np.array([100.0, 100.0, 100.0]),
             "high":  np.array([100.0, 100.0, 106.0]),     # target inside
             "low":   np.array([100.0, 100.0,  97.0]),     # and stop inside
             "close": np.array([100.0, 100.0, 101.0])}
        t = plan.run_plan(d["open"], d["high"], d["low"], d["close"],
                          i=1, side=1, stop_d=2, t1_d=4, t2_d=None, time_bars=5, spread=0)
        self.assertIn("stop", t["why"])
        self.assertLess(t["R"], 0)

    def test_the_time_stop_closes_at_the_market(self):
        d = bars([100] * 10)
        t = plan.run_plan(d["open"], d["high"], d["low"], d["close"],
                          i=1, side=1, stop_d=5, t1_d=10, t2_d=None, time_bars=3, spread=0)
        self.assertEqual(t["why"], "time")
        self.assertEqual(t["bars"], 3)

    def test_the_spread_is_paid_both_ways(self):
        d = bars([100, 100, 104, 104])
        free = plan.run_plan(d["open"], d["high"], d["low"], d["close"],
                             1, 1, 1, 2, None, 5, spread=0.0)
        paid = plan.run_plan(d["open"], d["high"], d["low"], d["close"],
                             1, 1, 1, 2, None, 5, spread=0.2)
        self.assertAlmostEqual(free["R"] - paid["R"], 0.2, places=6)

    def test_a_short_is_the_mirror_of_a_long(self):
        d = bars([100, 100, 96, 96])
        t = plan.run_plan(d["open"], d["high"], d["low"], d["close"],
                          1, -1, 2, 4, None, 5, spread=0)
        self.assertEqual(t["why"], "target1")
        self.assertAlmostEqual(t["R"], 2.0, places=6)

    def test_a_signal_on_the_last_bar_has_no_entry(self):
        d = bars([100, 101])
        self.assertIsNone(plan.run_plan(d["open"], d["high"], d["low"], d["close"],
                                        1, 1, 1, 2, None, 5, 0))


class AgainstTheory(unittest.TestCase):
    """A driftless walk must reproduce gambler's ruin: P(target first) = stop/(stop+target)."""

    def _winrate(self, R, seed=5, n=1500, stop=10.0):
        """Among trades that actually reached a barrier, with a stop many bar-ranges wide.

        Gambler's ruin is a continuous result. At a stop only one bar-range away the walk
        overshoots it badly, which pushes the win rate well above the textbook number."""
        d = walk(60000, seed=seed, vol=20.0)
        rng = np.random.default_rng(seed)
        atr = plan.seasonal_atr(d["epoch"], d["high"], d["low"], d["close"])
        picks = [(int(i), 1 if rng.random() < .5 else -1)
                 for i in rng.integers(50, len(d["close"]) - 5000, n)]
        tr = [t for t in plan.evaluate(d, picks, stop, stop * R, None, 20000, 0.0, atr)["trades"]
              if t["why"] != "time"]
        wins = sum(1 for t in tr if t["R"] > 0)
        return (wins / len(tr) if tr else float("nan")), len(tr)

    def test_one_to_one_wins_about_half(self):
        w, n = self._winrate(1.0)
        self.assertAlmostEqual(w, 0.50, delta=0.06, msg=f"{w:.3f} on {n}")

    def test_one_to_three_wins_about_a_quarter(self):
        w, n = self._winrate(3.0)
        self.assertAlmostEqual(w, 0.25, delta=0.07, msg=f"{w:.3f} on {n}")

    def test_a_one_atr_stop_departs_from_the_textbook(self):
        """Worth knowing before setting a real stop: at one bar-range the overshoot past the
        stop is as big as the stop, so a 1:3 plan wins far more than 25% and the breakeven
        figure printed beside it understates what the plan needs."""
        wide, _ = self._winrate(3.0, stop=10.0)
        tight, _ = self._winrate(3.0, stop=1.0)
        self.assertLess(abs(wide - 0.25), 0.07, f"wide {wide:.3f}")
        self.assertGreater(tight, wide + 0.03, f"tight {tight:.3f} vs wide {wide:.3f}")

    def test_a_wider_target_always_wins_less_often(self):
        self.assertGreater(self._winrate(1.0)[0], self._winrate(3.0)[0])

    def test_a_time_stop_manufactures_apparent_expectancy(self):
        """A time limit truncates losers - a trade drifting toward its stop exits at -0.3R
        instead of -1R - so a driftless walk shows a positive average. This is the single
        best argument for the coin-flip comparison: the plan looks profitable and the same
        plan on random entries looks exactly as profitable."""
        d = walk(60000, seed=7, vol=20.0)
        rng = np.random.default_rng(7)
        picks = [(int(i), 1 if rng.random() < .5 else -1)
                 for i in rng.integers(50, len(d["close"]) - 400, 1200)]
        real = plan.evaluate(d, picks, 1.0, 3.0, None, 400, 0.0)
        null = plan.coin_flip(d, 1200, [1, -1], 1.0, 3.0, None, 400, 0.0, seed=21)
        self.assertGreater(real["summary"]["avg_R"], 0.0, "time stop should inflate this")
        se = np.sqrt(real["summary"]["se_R"] ** 2 + null["summary"]["se_R"] ** 2)
        tstat = (real["summary"]["avg_R"] - null["summary"]["avg_R"]) / se
        self.assertLess(abs(tstat), 3.0, f"random entries must look the same, t={tstat:+.2f}")
        self.assertIn("not distinguishable", plan.verdict(real, null))

    def test_without_a_time_stop_expectancy_really_is_zero(self):
        """With a wide stop and no clock, a driftless walk pays nothing at any reward ratio.
        That is the claim the whole module rests on."""
        for R in (1.0, 3.0):
            d = walk(60000, seed=7, vol=20.0)
            rng = np.random.default_rng(7)
            picks = [(int(i), 1 if rng.random() < .5 else -1)
                     for i in rng.integers(50, len(d["close"]) - 20000, 1200)]
            s = plan.evaluate(d, picks, 10.0, 10.0 * R, None, 20000, 0.0)["summary"]
            self.assertLess(abs(s["avg_R"]), 3 * s["se_R"] + 0.08, f"R={R} avg {s['avg_R']:+.3f}")


class SeasonalATR(unittest.TestCase):
    def test_it_is_built_from_past_bars_only(self):
        d = walk(5000, seed=9)
        a = plan.seasonal_atr(d["epoch"], d["high"], d["low"], d["close"])
        d2 = {k: v.copy() for k, v in d.items()}
        for k in ("high", "low", "close", "open"):
            d2[k][3000:] *= 1.5
        b = plan.seasonal_atr(d2["epoch"], d2["high"], d2["low"], d2["close"])
        np.testing.assert_allclose(a[:2900], b[:2900], rtol=1e-9)

    def test_a_loud_hour_gets_a_bigger_atr(self):
        n = 24 * 400
        e = START + np.arange(n) * 3600.0
        c = np.full(n, 100.0)
        h = c + np.where((np.arange(n) % 24) == 13, 5.0, 0.5)
        l = c - np.where((np.arange(n) % 24) == 13, 5.0, 0.5)
        a = plan.seasonal_atr(e, h, l, c)
        loud = a[(np.arange(n) % 24) == 13]
        quiet = a[(np.arange(n) % 24) == 3]
        self.assertGreater(np.nanmedian(loud), 3 * np.nanmedian(quiet))

    def test_it_never_returns_zero_or_nan(self):
        a = plan.seasonal_atr(*[walk(3000, seed=4)[k] for k in ("epoch","high","low","close")])
        self.assertTrue(np.all(np.isfinite(a)) and np.all(a > 0))


class Summary(unittest.TestCase):
    def test_profit_factor_and_drawdown(self):
        t = [{"R": 2.0, "bars": 1, "why": "target1"}, {"R": -1.0, "bars": 1, "why": "stop"},
             {"R": -1.0, "bars": 1, "why": "stop"},   {"R": 2.0, "bars": 1, "why": "target1"}]
        s = plan.summarise(t, 2.0, 0.0)
        self.assertAlmostEqual(s["profit_factor"], 2.0, places=9)
        self.assertAlmostEqual(s["max_dd_R"], 2.0, places=9)
        self.assertEqual(s["worst_streak"], 2)
        self.assertAlmostEqual(s["win"], 0.5, places=9)

    def test_the_verdict_separates_the_three_outcomes(self):
        thin = {"summary": {"n": 5, "enough": False}}
        self.assertIn("TOO FEW", plan.verdict(thin, thin))
        losing = {"summary": {"n": 100, "enough": True, "avg_R": -0.2, "se_R": 0.05}}
        self.assertIn("LOSES", plan.verdict(losing, losing))
        same = {"summary": {"n": 100, "enough": True, "avg_R": 0.05, "se_R": 0.05}}
        self.assertIn("not distinguishable", plan.verdict(same, same))

    def test_a_real_edge_is_called_out(self):
        good = {"summary": {"n": 500, "enough": True, "avg_R": 0.40, "se_R": 0.03}}
        null = {"summary": {"n": 2000, "enough": True, "avg_R": -0.02, "se_R": 0.02}}
        self.assertIn("BEATS RANDOM", plan.verdict(good, null))


if __name__ == "__main__":
    unittest.main()
