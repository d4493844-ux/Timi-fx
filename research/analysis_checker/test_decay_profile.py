import os
import sys
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import decay_profile as dp  # noqa: E402


def bars(n=4000, vol=1.0, seed=3, drift_after=None, drift=0.0):
    """Minute bars. drift_after plants a post-signal drift for `drift_after` bars."""
    rng = np.random.default_rng(seed)
    epoch = np.arange(n, dtype=float) * 60.0
    step = rng.standard_normal(n) * vol
    close = 1000 + np.cumsum(step)
    high = close + np.abs(rng.standard_normal(n)) * vol * 0.4
    low = close - np.abs(rng.standard_normal(n)) * vol * 0.4
    openp = np.concatenate([[close[0]], close[:-1]])
    return {"epoch": epoch, "open": openp, "high": high, "low": low, "close": close}


def drifted(n=20000, vol=1.0, seed=3, every=200, dur=20, drift=0.5, score_link=False):
    """Bars where a signal is followed by real drift, and the rest of the path is flat.

    `every` must be large next to `dur`, otherwise the drift fills the whole series, the
    path itself trends, and random entries capture it as readily as the signal does. The
    quantity being tested is SELECTIVITY - does the signal find the drifting stretch -
    not whether the asset moved.
    """
    rng = np.random.default_rng(seed)
    epoch = np.arange(n, dtype=float) * 60.0
    mu = np.zeros(n)
    sigs = []
    for i in range(50, n - 200, every):
        strength = float(rng.uniform(0.4, 1.0)) if score_link else 1.0
        mu[i + 1:i + 1 + dur] += drift * strength
        sigs.append({"epoch": epoch[i], "side": 1.0, "symbol": "X",
                     "confidence": 50 + 50 * strength if score_link else 75})
    close = 1000 + np.cumsum(rng.standard_normal(n) * vol + mu)
    high = close + np.abs(rng.standard_normal(n)) * vol * 0.4
    low = close - np.abs(rng.standard_normal(n)) * vol * 0.4
    openp = np.concatenate([[close[0]], close[:-1]])
    return {"epoch": epoch, "open": openp, "high": high, "low": low, "close": close}, sigs


def plain_signals(d, every=40, side=None, seed=0):
    """side=None gives a balanced mix, which is what a real signal set looks like."""
    ep = d["epoch"]
    rng = np.random.default_rng(seed)
    out = []
    for i in range(50, len(ep) - 200, every):
        sd = side if side is not None else (1.0 if rng.random() < 0.5 else -1.0)
        out.append({"epoch": ep[i], "side": sd, "symbol": "X", "confidence": 75})
    return out


class TestNoLookahead(unittest.TestCase):
    """The entry fill must be the NEXT bar's open, never the signal bar's close."""

    def test_entry_is_next_open_not_signal_close(self):
        d = bars(600, seed=1)
        sig = [{"epoch": d["epoch"][100], "side": 1.0, "symbol": "X"}]
        p = dp.paths(d, sig, 5)
        atr = dp.plan.seasonal_atr(d["epoch"], d["high"], d["low"], d["close"])[100]
        want = (d["close"][101] - d["open"][101]) / atr
        self.assertAlmostEqual(p["markout"][0, 0], want, places=9)

    def test_a_signal_chosen_by_the_next_bar_would_show_up(self):
        """Deliberately cheat, to prove the measurement can detect cheating."""
        d = bars(3000, seed=2)
        ep = d["epoch"]
        cheat = [{"epoch": ep[i], "side": 1.0 if d["close"][i + 1] > d["open"][i + 1] else -1.0,
                  "symbol": "X"} for i in range(50, 2700, 10)]
        r = dp.analyse(d, cheat, 10, n_boot=200)
        self.assertGreater(r["peak_lo"], 0.0,
                           "a knowingly cheating signal must show positive markout")


class TestControls(unittest.TestCase):
    """A driftless index must read flat. This is the whole pipeline's sanity check."""

    def test_random_walk_markout_is_flat(self):
        d = bars(4000, seed=5)
        r = dp.analyse(d, plain_signals(d), 30, n_boot=300)
        self.assertLessEqual(r["peak_lo"], 0.0,
                             "a driftless series showed drift - lookahead somewhere")
        self.assertIn("CONTROL OK", dp.verdict(r, control=True))

    def test_random_walk_edge_ratio_sits_near_one(self):
        d = bars(4000, seed=6)
        r = dp.analyse(d, plain_signals(d), 30, n_boot=200)
        er = r["edge_ratio"][np.isfinite(r["edge_ratio"])]
        self.assertTrue(0.8 < float(np.mean(er)) < 1.25,
                        f"E-ratio averaged {np.mean(er):.2f} on a random walk")

    def test_shorts_are_flat_too(self):
        d = bars(4000, seed=8)
        r = dp.analyse(d, plain_signals(d, side=-1.0), 30, n_boot=200)
        self.assertLessEqual(r["peak_lo"], 0.0)

    def test_an_all_long_set_is_flat_against_the_placebo(self):
        """The failure that found the benchmark bug, kept as a test.

        Every signal long on one random walk: the raw markout picks up that path's own
        drift and a signal-level bootstrap cannot see it, because every signal shares the
        path. Subtracting the instrument's unconditional move is what fixes it.
        """
        for seed in (5, 17, 23, 31, 42):
            d = bars(4000, seed=seed)
            r = dp.analyse(d, plain_signals(d, side=1.0), 30, n_boot=300)
            dp.verdict(r, control=False)        # sets placebo_beat
            self.assertFalse(r["placebo_beat"],
                             f"seed {seed}: a driftless all-long set beat random entries")

    def test_one_sided_sets_are_flagged(self):
        d = bars(4000, seed=5)
        r = dp.analyse(d, plain_signals(d, side=1.0), 30, n_boot=200)
        self.assertEqual(r["long_share"], 1.0)

    def test_control_verdict_names_the_likely_cause(self):
        d = bars(3000, seed=2)
        ep = d["epoch"]
        cheat = [{"epoch": ep[i], "side": 1.0 if d["close"][i + 1] > d["open"][i + 1] else -1.0,
                  "symbol": "X"} for i in range(50, 2700, 10)]
        r = dp.analyse(d, cheat, 10, n_boot=200)
        v = dp.verdict(r, control=True)
        self.assertIn("CONTROL FAILED", v)
        self.assertIn("close", v)


class TestFindsRealDrift(unittest.TestCase):
    def test_planted_drift_is_detected(self):
        d, sigs = drifted(seed=4)
        r = dp.analyse(d, sigs, 40, n_boot=300)
        self.assertGreater(r["peak_lo"], 0.0, "a planted drift was missed")
        self.assertIn("DRIFT PRESENT", dp.verdict(r, control=False))

    def test_peak_lands_near_where_the_drift_stops(self):
        d, sigs = drifted(seed=12)
        r = dp.analyse(d, sigs, 40, n_boot=300)
        self.assertGreaterEqual(r["peak_bar"], 12)
        self.assertLessEqual(r["peak_bar"], 34)

    def test_edge_ratio_exceeds_one_when_drift_is_real(self):
        d, sigs = drifted(seed=14)
        r = dp.analyse(d, sigs, 30, n_boot=200)
        self.assertGreater(float(np.nanmax(r["edge_ratio"])), 1.1)


class TestIC(unittest.TestCase):
    def test_constant_score_gives_no_ic(self):
        d = bars(4000, seed=9)
        self.assertIsNone(dp.analyse(d, plain_signals(d), 20, n_boot=100)["ic"])

    def test_score_linked_to_drift_produces_positive_ic(self):
        d, sigs = drifted(seed=15, score_link=True)
        r = dp.analyse(d, sigs, 25, n_boot=100)
        self.assertIsNotNone(r["ic"])
        early = np.nanmean(r["ic"][:5])
        self.assertGreater(early, 0.0, "score that predicts drift should show positive IC")

    def test_decay_fit_reports_infinite_when_ic_does_not_fall(self):
        flat = np.full(20, 0.2)
        self.assertEqual(dp.decay_fit(flat)["half_life"], float("inf"))

    def test_decay_fit_recovers_a_planted_half_life(self):
        h = np.arange(1, 31)
        ic = 0.3 * np.exp(-h / 10.0)          # kappa 10 -> half life 6.93
        got = dp.decay_fit(ic)["half_life"]
        self.assertAlmostEqual(got, 10.0 * np.log(2), places=4)


class TestGuards(unittest.TestCase):
    def test_signals_outside_the_candle_range_are_counted_not_dropped_silently(self):
        d = bars(500, seed=1)
        sigs = [{"epoch": d["epoch"][100], "side": 1.0, "symbol": "X"},
                {"epoch": d["epoch"][-2], "side": 1.0, "symbol": "X"},
                {"epoch": d["epoch"][0] - 99999, "side": 1.0, "symbol": "X"}]
        r = dp.analyse(d, sigs, 20, n_boot=50)
        self.assertEqual(r["n"] + r["skipped"], 3)
        self.assertGreaterEqual(r["skipped"], 2)

    def test_a_setup_worse_than_random_is_reported_as_such(self):
        """The live Boom 500 run hit this: markout negative at all 20 horizons, and the
        verdict said UNDERPOWERED because the check only looked at the winning tail."""
        d, sigs = drifted(seed=8, drift=0.5)
        for s_ in sigs:                      # invert every signal: deliberately wrong way
            s_["side"] = -1.0
        r = dp.analyse(d, sigs, 20, n_boot=300, cost_bps=2.0)
        v = dp.verdict(r, control=False)
        self.assertIn("WORSE THAN RANDOM", v)
        self.assertTrue(r.get("worse_than_random"))
        self.assertGreaterEqual(r["n_negative"], 16)

    def test_side_filter_keeps_only_that_direction(self):
        """A blended sample averages the two sides. On a spike instrument they are not
        mirror images, so a result belonging to one side can vanish in the blend."""
        d, sigs = drifted(seed=8, drift=0.5)
        for k, s_ in enumerate(sigs):
            s_["side"] = 1.0 if k % 2 == 0 else -1.0
        longs = [s_ for s_ in sigs if float(s_["side"]) == 1.0]
        self.assertGreater(len(longs), 0)
        self.assertLess(len(longs), len(sigs))
        r_all = dp.analyse(d, sigs, 10, n_boot=200, cost_bps=2.0)
        r_buy = dp.analyse(d, longs, 10, n_boot=200, cost_bps=2.0)
        self.assertEqual(r_buy["n"], len(longs))
        self.assertAlmostEqual(r_buy["long_share"], 1.0, places=6)
        self.assertLess(r_buy["n"], r_all["n"])

    def test_a_flat_setup_is_not_called_worse_than_random(self):
        d = bars(4000, seed=5)
        r = dp.analyse(d, plain_signals(d), 20, n_boot=300, cost_bps=2.0)
        self.assertNotIn("WORSE THAN RANDOM", dp.verdict(r, control=False))

    def test_underpowered_is_not_reported_as_a_null(self):
        """A floor wider than the cost is missing evidence, not a finding.

        The live Boom 500 run hit this: 58 signals gave a 3.1 ATR floor against a 0.76
        ATR cost, and the verdict read "NO MEASURABLE DRIFT" as though that settled it.
        """
        d = bars(4000, seed=5)
        sigs = plain_signals(d, every=400, side=1.0)     # deliberately few
        r = dp.analyse(d, sigs, 30, n_boot=200, cost_bps=2.0)
        if r["placebo_max_p95"] and r["cost_atr"] and r["placebo_max_p95"] > r["cost_atr"]:
            v = dp.verdict(r, control=False)
            self.assertIn("UNDERPOWERED", v)
            self.assertNotIn("NO MEASURABLE DRIFT", v)

    def test_candle_coverage_is_reported(self):
        d, sigs = drifted(seed=4)
        r = dp.analyse(d, sigs, 20, n_boot=100, cost_bps=2.0)
        self.assertEqual(r["candles"]["bars"], len(d["epoch"]))
        self.assertIn("candles:", dp.format_report(r, "X"))
        self.assertGreater(r["cost_atr"], 0)

    def test_no_usable_signals_is_reported(self):
        d = bars(300, seed=1)
        r = dp.analyse(d, [{"epoch": d["epoch"][0] - 1e6, "side": 1.0, "symbol": "X"}], 10)
        self.assertEqual(r["n"], 0)
        self.assertIn("Nothing measured", dp.verdict(r, False))

    def test_band_is_withheld_when_there_are_too_few_signals(self):
        d = bars(1000, seed=1)
        sigs = plain_signals(d, every=300)
        r = dp.analyse(d, sigs, 10, n_boot=50)
        if r["n"] < 2 * dp.BLOCK:
            # The bootstrap band is withheld, but the placebo still gives a verdict -
            # which is the point of having it.
            self.assertFalse(r["markout"]["enough"])
            self.assertIsNotNone(r["placebo_max_p95"])

    def test_report_renders(self):
        d, sigs = drifted(seed=4)
        r = dp.analyse(d, sigs, 20, n_boot=100)
        out = dp.format_report(r, "X", control=False)
        self.assertIn("markout", out)
        self.assertIn("E-ratio", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
