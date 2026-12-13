import os
import sys
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import ict  # noqa: E402

START = 1735689600.0


def bars_from(closes, spread=0.5):
    c = np.asarray(closes, float)
    o = np.concatenate([[c[0]], c[:-1]])
    return {"epoch": START + np.arange(len(c)) * 60.0, "open": o,
            "high": np.maximum(o, c) + spread, "low": np.minimum(o, c) - spread, "close": c}


def zigzag(legs=12, leg=6, up=1.0, start=100.0, amp=4.0):
    """Price that actually swings. A smooth line has no interior swing points, so it has no structure to
    break: ICT structure is defined on swings, not on slope."""
    c = [start]
    for i in range(legs):
        rise = amp * (1.0 if i % 2 == 0 else -1.0) + up * amp * 0.45
        for j in range(leg):
            c.append(c[-1] + rise / leg)
    return bars_from(c, spread=0.05)


def ohlc(rows):
    """Explicit OHLC, for cases where the close-to-close helper cannot express the shape."""
    a = np.asarray(rows, float)
    return {"epoch": START + np.arange(len(a)) * 60.0, "open": a[:, 0], "high": a[:, 1],
            "low": a[:, 2], "close": a[:, 3]}


def walk(n=2000, seed=1, start=1000.0, vol=5.0):
    r = np.random.default_rng(seed).normal(0, vol / 1e4, n)
    return bars_from(start * np.exp(np.cumsum(r)))


class Swings(unittest.TestCase):
    def test_a_clean_peak_is_a_swing_high(self):
        d = bars_from([10, 11, 15, 11, 10], spread=0.0)
        sh, sl = ict.swings(d["high"], d["low"], k=2)
        self.assertTrue(sh[2])
        self.assertFalse(sh[1])

    def test_a_swing_is_not_knowable_until_k_bars_later(self):
        self.assertEqual(ict.confirmed_at(10, 2), 12)

    def test_edges_cannot_be_swings(self):
        d = walk(50)
        sh, sl = ict.swings(d["high"], d["low"], k=2)
        self.assertFalse(sh[:2].any() or sh[-2:].any())
        self.assertFalse(sl[:2].any() or sl[-2:].any())


class NoLookahead(unittest.TestCase):
    """The whole value of this module is that its labels could have been produced live."""

    def test_rewriting_the_future_leaves_earlier_events_untouched(self):
        d = walk(1500, seed=3)
        CUT = 1000
        base = ict.structure_events(d["high"], d["low"], d["close"])
        d2 = {k: (v.copy() if hasattr(v, "copy") else v) for k, v in d.items()}
        rng = np.random.default_rng(99)
        for key in ("open", "high", "low", "close"):
            d2[key][CUT:] = d2[key][CUT:] * np.exp(rng.normal(0, 0.03, len(d2[key]) - CUT))
        alt = ict.structure_events(d2["high"], d2["low"], d2["close"])
        a = [e for e in base if e["bar"] < CUT - ict.SWING_K]
        b = [e for e in alt if e["bar"] < CUT - ict.SWING_K]
        self.assertEqual(len(a), len(b))
        for x, y in zip(a, b):
            self.assertEqual((x["bar"], x["kind"], x["dir"]), (y["bar"], y["kind"], y["dir"]))

    def test_a_gap_is_known_on_its_third_bar(self):
        d = bars_from([100, 100, 120, 121], spread=0.0)
        g = ict.fair_value_gaps(d["high"], d["low"])
        self.assertTrue(all(x["bar"] >= 2 for x in g))

    def test_an_order_block_is_dated_by_when_the_break_happened(self):
        d = walk(800, seed=5)
        ev = ict.structure_events(d["high"], d["low"], d["close"])
        obs = ict.order_blocks(d["open"], d["high"], d["low"], d["close"], ev)
        for o in obs:
            self.assertGreaterEqual(o["known_at"], o["bar"])

    def test_gap_fill_only_looks_between_the_gap_and_now(self):
        #            open  high   low  close      bar 2 leaves a gap above bar 0's high of 101
        d = ohlc([[100, 101,  99, 100],
                  [100, 112,  99, 110],
                  [110, 120, 108, 118],
                  [118, 119, 115, 116],
                  [116, 117,  90,  95]])          # bar 4 trades back down through the gap
        gaps = [g for g in ict.fair_value_gaps(d["high"], d["low"]) if g["bar"] == 2]
        self.assertTrue(gaps, "bar 2 should leave a bullish gap from 101 to 108")
        self.assertTrue(ict.gap_filled(gaps, d["high"], d["low"], upto=3), "still open at bar 3")
        self.assertFalse(ict.gap_filled(gaps, d["high"], d["low"], upto=4), "filled by bar 4")


class Structure(unittest.TestCase):
    def test_a_rising_market_breaks_structure_upward(self):
        d = zigzag(legs=14, up=1.0)
        ev = ict.structure_events(d["high"], d["low"], d["close"])
        self.assertTrue(ev, "a zig-zag uptrend should break structure")
        self.assertGreater(sum(1 for e in ev if e["dir"] > 0), sum(1 for e in ev if e["dir"] < 0))

    def test_a_smooth_line_has_no_structure_to_break(self):
        """Not a bug: ICT structure is defined on swing points, and a monotonic line has none."""
        d = bars_from(list(np.linspace(100, 140, 60)), spread=0.0)
        self.assertEqual(ict.structure_events(d["high"], d["low"], d["close"]), [])

    def test_a_turn_produces_a_change_of_character(self):
        up = zigzag(legs=10, up=1.0, start=100.0)
        dn = zigzag(legs=10, up=-1.0, start=float(up["close"][-1]))
        d = {k: np.concatenate([up[k], dn[k]]) for k in ("open", "high", "low", "close")}
        d["epoch"] = START + np.arange(len(d["close"])) * 60.0
        ev = ict.structure_events(d["high"], d["low"], d["close"])
        self.assertTrue(any(e["kind"] == "CHoCH" and e["dir"] < 0 for e in ev),
                        f"got {[(e['kind'], e['dir']) for e in ev]}")

    def test_the_first_break_is_never_a_change_of_character(self):
        d = walk(600, seed=7)
        ev = ict.structure_events(d["high"], d["low"], d["close"])
        if ev:
            self.assertEqual(ev[0]["kind"], "BOS")


class Zones(unittest.TestCase):
    def test_bullish_and_bearish_gaps_are_told_apart(self):
        up = ict.fair_value_gaps(*[bars_from([100, 100, 120, 120], spread=0.0)[k] for k in ("high", "low")])
        dn = ict.fair_value_gaps(*[bars_from([120, 120, 100, 100], spread=0.0)[k] for k in ("high", "low")])
        self.assertTrue(any(g["dir"] == 1 for g in up))
        self.assertTrue(any(g["dir"] == -1 for g in dn))

    def test_the_bottom_of_a_range_reads_as_discount(self):
        c = list(np.linspace(120, 100, 60))
        d = bars_from(c)
        self.assertEqual(ict.dealing_range(d["high"], d["low"], 59)["zone"], "discount")

    def test_the_top_of_a_range_reads_as_premium(self):
        d = bars_from(list(np.linspace(100, 120, 60)))
        self.assertEqual(ict.dealing_range(d["high"], d["low"], 59)["zone"], "premium")

    def test_killzones_map_to_the_right_hours(self):
        for hour, want in ((1, "asian"), (8, "london"), (13, "newyork"), (20, "outside")):
            t = 1735689600.0 + hour * 3600
            self.assertEqual(ict.killzone(t), want, hour)


class BaseRates(unittest.TestCase):
    def test_a_random_walk_gives_no_setup_an_edge(self):
        d = walk(3000, seed=11)
        r = ict.analyse(d, horizon=10, cost_bps=2.0)
        for name, v in r["rates"].items():
            if v.get("enough"):
                self.assertLess(v["mean_bps"], 5.0, name)

    def test_the_spread_is_charged(self):
        d = walk(2500, seed=12)
        free = ict.analyse(d, horizon=10, cost_bps=0.0)["rates"]
        paid = ict.analyse(d, horizon=10, cost_bps=4.0)["rates"]
        for name in free:
            if free[name].get("enough") and paid[name].get("enough"):
                self.assertAlmostEqual(free[name]["mean_bps"] - paid[name]["mean_bps"], 4.0, places=6)

    def test_a_detection_floor_comes_with_every_rate(self):
        r = ict.analyse(walk(2500, seed=13), horizon=10)
        for v in r["rates"].values():
            if v.get("enough"):
                self.assertAlmostEqual(v["detectable_bps"], 1.96 * v["se_bps"], places=9)

    def test_too_few_occurrences_is_said_not_guessed(self):
        r = ict.analyse(walk(220, seed=14), horizon=10)
        self.assertTrue(any(not v.get("enough") for v in r["rates"].values()))

    def test_forward_return_enters_at_the_signal_bar_close(self):
        c = np.array([100.0, 110.0, 121.0])
        self.assertAlmostEqual(ict.forward_return(c, 0, 2, 1), 2100.0, places=6)
        self.assertAlmostEqual(ict.forward_return(c, 0, 2, -1), -2100.0, places=6)
        self.assertIsNone(ict.forward_return(c, 2, 2, 1))


class Report(unittest.TestCase):
    def test_the_read_names_structure_range_and_killzone(self):
        txt = ict.format_read(ict.analyse(walk(2000, seed=15)), "BOOM500")
        for word in ("STRUCTURE", "RANGE", "OPEN FVGs", "WHAT THESE HAVE BEEN WORTH", "Killzone"):
            self.assertIn(word, txt)

    def test_a_null_result_says_not_to_lean_on_the_read(self):
        txt = ict.format_read(ict.analyse(walk(3000, seed=16)), "BOOM500")
        self.assertIn("None of these beat random entries", txt)
        self.assertIn("not as a reason to take the trade", txt)

    def test_the_read_alone_can_be_produced_without_rates(self):
        r = ict.analyse(walk(800, seed=17), rates=False)
        self.assertNotIn("rates", r)
        self.assertIn("STRUCTURE", ict.format_read(r, "R_100"))


if __name__ == "__main__":
    unittest.main()
