import json
import os
import random
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import risk_sim, signal_bridge as sb, tick_scalp as ts, trials  # noqa: E402


class BHY(unittest.TestCase):
    def test_stricter_than_bh(self):
        ps = [0.005] + [0.5] * 9
        self.assertEqual(sb.benjamini_hochberg(ps)[0], True)       # 0.005 <= 0.10 * 1 / 10
        self.assertEqual(sb.benjamini_yekutieli(ps)[0], False)     # 0.005 > 0.10 / (10 * 2.93)

    def test_strong_signal_survives(self):
        self.assertEqual(sb.benjamini_yekutieli([1e-6, 0.4, 0.9, 0.7]), [True, False, False, False])

    def test_never_accepts_more_than_bh(self):
        rng = random.Random(4)
        for _ in range(200):
            ps = [rng.random() ** 3 for _ in range(rng.randint(1, 40))]
            bh, by = sb.benjamini_hochberg(ps), sb.benjamini_yekutieli(ps)
            self.assertTrue(all(b or not y for b, y in zip(bh, by)))

    def test_empty_and_extra_m(self):
        self.assertEqual(sb.benjamini_yekutieli([]), [])
        base = sb.benjamini_yekutieli([0.001, 0.02])
        charged = sb.benjamini_yekutieli([0.001, 0.02], extra_m=500)       # charged for 500 earlier tries
        self.assertTrue(sum(charged) <= sum(base))
        self.assertEqual(charged, [False, False])


class Ledger(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "ledger.json")
        self.old = os.environ.get("TIMI_TRIAL_LOG")
        os.environ["TIMI_TRIAL_LOG"] = self.path

    def tearDown(self):
        if self.old is None:
            os.environ.pop("TIMI_TRIAL_LOG", None)
        else:
            os.environ["TIMI_TRIAL_LOG"] = self.old

    def test_accumulates(self):
        self.assertEqual(trials.total(), 0)
        self.assertEqual(trials.record("a", 36), 36)
        self.assertEqual(trials.record("a", 36), 72)
        self.assertEqual(trials.record("b", 5), 77)
        self.assertEqual(trials.by_tag(), {"a": 72, "b": 5})
        self.assertIn("77", trials.line())
        self.assertIn("about 4", trials.line())          # 77 * 0.05 = 3.85

    def test_off_and_broken_file(self):
        os.environ["TIMI_TRIAL_LOG"] = "off"
        self.assertEqual(trials.record("x", 10), 0)
        os.environ["TIMI_TRIAL_LOG"] = self.path
        with open(self.path, "w") as f:
            f.write("not json")
        self.assertEqual(trials.total(), 0)
        self.assertEqual(trials.record("x", 3), 3)       # recovers by starting a fresh ledger

    def test_grid_counts_once(self):
        rng = np.random.default_rng(1)
        d = {"t": 1_700_000_000.0 + np.arange(6000), "p": 100 * np.exp(np.cumsum(rng.normal(0, 2e-5, 6000)))}
        ts.run_grid(d, 0.0, record=False)
        self.assertEqual(trials.total(), 0)
        res = ts.run_grid(d, 1e-5)
        self.assertEqual(trials.total(), len(res))


class RiskSim(unittest.TestCase):
    @staticmethod
    def small_wins_big_losses(n=2000, seed=2):
        rng = np.random.default_rng(seed)
        win = rng.random(n) < 0.98
        return np.where(win, 0.0002, -0.0100)            # +2 bps nearly always, -100 bps now and then: mean -0.4 bps

    def test_kelly_zero_without_edge(self):
        self.assertEqual(risk_sim.kelly_leverage(self.small_wins_big_losses()), 0.0)
        rng = np.random.default_rng(1)
        pos = rng.normal(0.001, 0.01, 5000)
        k = risk_sim.kelly_leverage(pos)
        self.assertAlmostEqual(k, 0.001 / 0.0001, delta=2.0)

    def test_more_leverage_more_ruin(self):
        net = self.small_wins_big_losses()
        low = risk_sim.simulate(net, 1, trades=300, sims=800)
        high = risk_sim.simulate(net, 30, trades=300, sims=800)
        self.assertGreater(high["p_ruin"], low["p_ruin"])
        self.assertGreater(high["dd95"], low["dd95"])
        self.assertGreater(high["p_ruin"], 0.5)

    def test_edge_at_low_leverage_is_safe(self):
        rng = np.random.default_rng(3)
        net = rng.normal(0.002, 0.004, 1500)
        r = risk_sim.simulate(net, 1, trades=300, sims=800)
        self.assertLess(r["p_ruin"], 0.01)
        self.assertGreater(r["median_final"], 1.0)

    def test_blocks_keep_streaks(self):
        # losses arrive in one run of 10 per 100 trades; a plain shuffle spreads them out among the wins, blocks keep the run
        net = np.tile(np.r_[np.full(90, 0.0005), np.full(10, -0.004)], 10)
        plain = risk_sim.simulate(net, 10, trades=300, sims=1500, block=1)
        blocked = risk_sim.simulate(net, 10, trades=300, sims=1500, block=100)
        self.assertGreater(blocked["dd50"], plain["dd50"] + 0.1)
        self.assertGreater(blocked["p_ruin"], plain["p_ruin"])

    def test_wipeout_floor(self):
        net = np.array([-0.5, 0.01] * 30)
        r = risk_sim.simulate(net, 10, trades=50, sims=200)
        self.assertGreater(r["p_wipeout"], 0.9)          # a 50% loss at 10x is more than the account
        self.assertTrue(np.isfinite(r["median_final"]))

    def test_report_and_load(self):
        net = np.tile(np.r_[np.full(49, 0.0002), -0.0100], 8)         # average slightly below zero
        txt = risk_sim.report(net, (1, 10), trades=100, sims=300)
        self.assertIn("ZERO", txt)
        self.assertIn("chance of ruin", txt)
        path = os.path.join(tempfile.mkdtemp(), "t.txt")
        with open(path, "w") as f:
            f.write("bps\n" + "\n".join(f"{v * 1e4:.2f}" for v in net))
        back = risk_sim.load_bps(path)
        self.assertEqual(len(back), 400)
        self.assertAlmostEqual(float(back[0]), float(net[0]), places=6)
        with self.assertRaises(ValueError):
            risk_sim.simulate([0.01], 1)

    def test_replay_report_has_risk_block(self):
        net = [round(float(v) * 1e4, 2) for v in np.tile(np.r_[np.full(49, 0.0002), -0.0100], 6)]
        g = {"symbol": "BOOM500", "side": "SELL", "mode": "hold", "n": 300, "win": 0.98, "exp_bps": -0.4, "rand_bps": -0.3,
             "p": 0.6, "verdict": "NO BETTER THAN CHANCE", "net_bps": net, "thirds_bps": [0, 0, 0]}
        lines = sb._risk_lines([g])
        self.assertTrue(any("RISK AT 10x" in x for x in lines))
        self.assertTrue(any("BOOM500*" in x for x in lines))
        self.assertEqual(sb._risk_lines([{**g, "net_bps": None}]), [])      # old saved results still format


if __name__ == "__main__":
    unittest.main()
