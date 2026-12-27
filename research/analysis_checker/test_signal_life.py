import math
import os
import random
import sys
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import signal_life as sl  # noqa: E402

LAM = 1 / 500.0
SPIKES = [3.0, 4.0, 5.0, 6.0, 6.0, 7.0, 8.0, 9.0, 11.0, 15.0]   # mean 7.4
DRIFT = LAM * sum(SPIKES) / len(SPIKES)                          # fair


class Calculator(unittest.TestCase):
    def test_half_life_is_ln2_over_the_deadly_spike_rate(self):
        r = sl.life(0.0, 8.5, 6.6, 0, 498, DRIFT, LAM, SPIKES)   # spikes above 8.5: 3 of 10
        self.assertAlmostEqual(r["half_life_min"], math.log(2) / (LAM * 0.3) / 60.0, places=6)

    def test_fresh_trade_with_a_full_stop_is_alive(self):
        r = sl.life(0.0, 9.6, 6.6, 0, 498, DRIFT, LAM, SPIKES)
        self.assertGreater(r["survive"], 0.5)
        self.assertFalse(sl.spent(r))

    def test_trade_knocked_back_near_its_stop_early_is_spent(self):
        r = sl.life(-7.0, 2.6, 6.6, 60, 498, DRIFT, LAM, SPIKES)
        self.assertTrue(sl.spent(r))

    def test_safe_trade_is_never_spent(self):
        r = sl.life(7.0, 16.6, 6.6, 120, 498, DRIFT, LAM, SPIKES)
        self.assertEqual(r["survive"], 1.0)

    def test_more_cushion_never_shortens_life(self):
        prev = -1.0
        for c in [1, 2, 4, 6, 8, 10, 14]:
            r = sl.life(c - 9.6, c, 6.6, 30, 498, DRIFT, LAM, SPIKES)
            self.assertGreaterEqual(r["half_life_min"], prev)
            prev = r["half_life_min"]

    def test_the_clock_caps_the_window(self):
        a = sl.life(-3.0, 6.6, 6.6, 0, 498, DRIFT, LAM, SPIKES)
        b = sl.life(-3.0, 6.6, 6.6, 400, 498, DRIFT, LAM, SPIKES)
        self.assertLessEqual(b["window_s"], 98.0 + 1e-9)
        self.assertGreater(b["survive"], a["survive"])


class Replay(unittest.TestCase):
    def test_fair_index_keeps_the_average_and_cuts_losses_past_the_stop(self):
        ix = sl.Boom500(6.1, 11.3)
        trades = [dict(stop_u=9.6, tgt_u=16.0, spread_u=0.54, lots=1.0)] * 30
        res = sl.replay(trades, ix, 40)
        a, b = res["today"], res["with signal life"]
        n = 30
        self.assertLess(abs(a["net"] - b["net"]) / n, 0.35)       # average per trade within noise
        self.assertLess(b["past_stop"], a["past_stop"])

    def test_same_paths_for_both_plans(self):
        ix = sl.Boom500(6.1, 11.3)
        tr = dict(stop_u=9.6, tgt_u=16.0, spread_u=0.54, lots=1.0)
        for m in range(20):
            x = sl.run_trade(tr, ix, random.Random(m), False)
            y = sl.run_trade(tr, ix, random.Random(m), True)
            if y[2] != "life":
                self.assertEqual(x, y)


if __name__ == "__main__":
    unittest.main()
