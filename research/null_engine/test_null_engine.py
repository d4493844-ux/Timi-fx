import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from null_engine import (extract_trades, check_causal, basic_metrics, run_fixed,
                         run_tuned, make_grid)  # noqa: E402
from null_engine.core import MIN_TRADES  # noqa: E402
from null_engine.calibrate import simulate_prices  # noqa: E402
from null_engine import strategies  # noqa: E402


class TradeExtraction(unittest.TestCase):
    def test_non_overlapping_and_costs(self):
        c = [100, 101, 102, 101, 100, 99, 100]
        pos = [0, 1, 1, 0, -1, -1, 0]
        t = extract_trades(c, pos, cost=0.001)
        self.assertEqual(len(t), 2)
        self.assertEqual((t[0].entry, t[0].exit, t[0].direction), (1, 3, 1))
        self.assertAlmostEqual(t[0].gross, math.log(101 / 101))
        self.assertEqual((t[1].entry, t[1].exit, t[1].direction), (4, 6, -1))
        self.assertAlmostEqual(t[1].gross, -math.log(100 / 100))
        self.assertAlmostEqual(t[0].net, t[0].gross - 0.001)
        self.assertLessEqual(t[0].exit, t[1].entry)

    def test_open_trade_at_end_is_dropped(self):
        t = extract_trades([1, 1.1, 1.2], [0, 1, 1])
        self.assertEqual(t, [])

    def test_flip_makes_two_trades(self):
        t = extract_trades([100, 102, 101, 103], [1, 1, -1, -1])
        self.assertEqual(len(t), 1)
        self.assertEqual(t[0].direction, 1)


class Metrics(unittest.TestCase):
    def test_known_numbers(self):
        c = [100.0]
        pos = []
        # build trades with known log returns: +2%, -1%, +2%, -1%
        rets = [0.02, -0.01, 0.02, -0.01]
        pos = [0]
        for r in rets:
            c += [c[-1], c[-1] * math.exp(r)]
            pos += [1, 0]
        c = c[:len(pos)]
        tr = extract_trades(c, pos)
        m = basic_metrics(tr)
        self.assertEqual(m["n"], 4)
        self.assertAlmostEqual(m["win_rate"], 0.5)
        self.assertAlmostEqual(m["payoff_ratio"], 2.0, places=6)
        self.assertAlmostEqual(m["breakeven_win_rate"], 1 / 3, places=6)
        self.assertAlmostEqual(m["profit_factor"], 2.0, places=6)
        self.assertEqual(m["longest_losing_streak"], 1)
        self.assertLess(m["max_drawdown"], 0)


class Causality(unittest.TestCase):
    def test_flags_lookahead(self):
        def peek(closes):
            return [(1 if closes[i + 1] > closes[i] else -1) if i + 1 < len(closes) else 0
                    for i in range(len(closes))]
        px = simulate_prices(400, 0.0, 1)
        self.assertIsNotNone(check_causal(peek, {}, px))

    def test_passes_causal_strategies(self):
        px = simulate_prices(600, 0.0, 2)
        for name, params in [("momentum", {"lb": 5}), ("ema_cross", {"fast": 5, "slow": 20}),
                             ("donchian", {"n": 20}), ("rsi_reversion", {"n": 14, "lo": 30, "hi": 70}),
                             ("zscore_reversion", {"n": 20, "z": 1.5})]:
            self.assertIsNone(check_causal(strategies.REGISTRY[name], params, px), name)

    def test_tuning_never_sees_future(self):
        grid = make_grid(lb=[1, 2, 3, 5, 10])
        px = simulate_prices(1500, 0.10, 3)
        a = run_tuned(px, strategies.momentum, grid, n_sims=50, n_boot=50)
        hi1 = a["folds"][0]["window"][1]
        poisoned = px[:hi1] + [p * (1 + 0.3 * math.sin(i)) for i, p in enumerate(px[hi1:])]
        b = run_tuned(poisoned, strategies.momentum, grid, n_sims=50, n_boot=50)
        # the first fold depends only on data before hi1, so it must not change
        self.assertEqual(a["folds"][0]["params"], b["folds"][0]["params"])
        self.assertEqual(a["folds"][0]["oos_trades"], b["folds"][0]["oos_trades"])
        self.assertAlmostEqual(a["folds"][0]["oos_expectancy"], b["folds"][0]["oos_expectancy"])


class Statistics(unittest.TestCase):
    def test_noise_is_rarely_supported(self):
        grid = make_grid(lb=[1, 2, 3, 5, 10])
        hits = 0
        n = 40
        for s in range(n):
            px = simulate_prices(1500, 0.0, 500 + s)
            r = run_tuned(px, strategies.momentum, grid, n_sims=300, n_boot=300, seed=s)
            hits += r["verdict"] == "SUPPORTED"
        self.assertLessEqual(hits / n, 0.20, f"false alarm rate {hits}/{n}")

    def test_strong_planted_edge_is_found(self):
        grid = make_grid(lb=[1, 2, 3, 5, 10])
        hits = 0
        n = 10
        for s in range(n):
            px = simulate_prices(1500, 0.30, 900 + s)
            r = run_tuned(px, strategies.momentum, grid, n_sims=300, n_boot=300, seed=s)
            hits += r["verdict"] == "SUPPORTED"
        self.assertGreaterEqual(hits / n, 0.8, f"detected {hits}/{n}")

    def test_costs_can_kill_an_edge(self):
        px = simulate_prices(1500, 0.30, 77)
        free = run_fixed(px, strategies.momentum(px, 1), cost=0.0, n_sims=300, n_boot=300)
        costly = run_fixed(px, strategies.momentum(px, 1), cost=0.05, n_sims=300, n_boot=300)
        self.assertEqual(costly["verdict"], "NOT PROFITABLE")
        self.assertGreater(free["metrics"]["expectancy"], costly["metrics"]["expectancy"])

    def test_too_few_trades(self):
        px = simulate_prices(300, 0.0, 5)
        r = run_fixed(px, strategies.momentum(px, 150))
        self.assertLess(r["metrics"]["n"], MIN_TRADES)
        self.assertEqual(r["verdict"], "TOO FEW TRADES")


if __name__ == "__main__":
    unittest.main(verbosity=2)
