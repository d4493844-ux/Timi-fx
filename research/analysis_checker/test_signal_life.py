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


class NoPath(unittest.TestCase):
    def test_knocked_back_late_with_no_way_back_to_break_even_is_spent(self):
        # -0.5 R at minute 5: 3.3 minutes of grind cannot bring it back to break-even
        r = sl.life(-4.8, 4.8, 6.6, 300, 498, DRIFT, LAM, SPIKES, 9.6)
        self.assertEqual(r["no_path"], 1.0)
        self.assertTrue(sl.spent(r))

    def test_fresh_trade_has_a_path(self):
        r = sl.life(-0.5, 9.1, 6.6, 5, 498, DRIFT, LAM, SPIKES, 9.6)
        self.assertEqual(r["no_path"], 0.0)

    def test_past_the_clock_the_no_path_test_is_off(self):
        r = sl.life(3.0, 12.6, 6.6, 520, 498, DRIFT, LAM, SPIKES, 9.6)
        self.assertEqual(r["no_path"], 0.0)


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


class NothingCanReachIt(unittest.TestCase):
    """v2.22: when no measured spike reaches the stop, the trade is safe, not spent."""

    def test_a_cushion_past_every_spike_is_held_not_closed(self):
        # biggest spike in SPIKES is 15.0; a 20-unit cushion is past all of them
        r = sl.life(10.4, 20.0, 6.6, 120, 498, DRIFT, LAM, SPIKES, 9.6)
        self.assertEqual(r["survive"], 1.0)
        self.assertFalse(sl.spent(r))

    def test_the_winning_trade_short_of_the_hand_off_is_held(self):
        # +6.0 with a 15.6u cushion and no spike that big: v2.21 closed this
        spikes = [j for j in SPIKES if j <= 15.0]
        r = sl.life(6.0, 15.6, 6.6, 120, 498, DRIFT, LAM, spikes, 9.6)
        self.assertEqual(r["survive"], 1.0)
        self.assertFalse(sl.spent(r))

    def test_one_reachable_spike_brings_the_risk_back(self):
        r = sl.life(6.0, 15.6, 6.6, 120, 498, DRIFT, LAM, SPIKES + [40.0], 9.6)
        self.assertLess(r["survive"], 1.0)

    def test_no_path_still_wins_over_safety(self):
        # deeply down and out of clock: closed even though nothing can reach the stop
        r = sl.life(-8.0, 40.0, 6.6, 480, 498, DRIFT, LAM, SPIKES, 9.6)
        self.assertEqual(r["no_path"], 1.0)
        self.assertTrue(sl.spent(r))


if __name__ == "__main__":
    unittest.main()
