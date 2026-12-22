import csv
import os
import sys
import tempfile
import time
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import bot, signal_bridge as sb  # noqa: E402
from analysis_checker.test_checker import ohlc_from_prices  # noqa: E402
from null_engine.calibrate import simulate_prices  # noqa: E402

MSG = ("\U0001F916 TIMI SIGNAL\nSymbol: frxEURUSD\nAction: BUY\nConfidence: 62%\nEntry: 1.10000\n"
       "SL: 1.09890 | -0.10%\nTP: 1.10165 | +0.15%\nRR: 1:1.5\nHold: 30min")


def minute_data(n=20000, seed=3):
    d = ohlc_from_prices(simulate_prices(n, 0.0, seed, sigma=0.0004), tf=60)
    d["epoch"] = d["epoch"] - d["epoch"][-1] + time.time() - 600   # ends ten minutes ago
    return d


class Bridge(unittest.TestCase):
    def test_parse(self):
        s = sb.parse_signal_text(MSG)
        self.assertEqual((s["symbol"], s["side"], s["hold"]), ("frxEURUSD", 1, 30))
        self.assertAlmostEqual(s["sl_pct"], 0.001)
        self.assertAlmostEqual(s["tp_pct"], 0.0015)
        self.assertIsNone(sb.parse_signal_text("hello"))
        self.assertIsNone(sb.parse_signal_text("SIGNAL:frxEURUSD:BUY:62"))
        self.assertTrue(sb.parse_signal_text(MSG.replace("TIMI SIGNAL", "TIMI SIGNAL (Monitor Only)"))["monitor_only"])

    def test_csv_and_mapping(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "s.csv")
            with open(p, "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["created_at", "symbol", "action", "confidence", "sl_pct", "tp_pct", "optimal_hold_mins"])
                w.writerow(["2026-12-01T10:00:00+00:00", "Volatility 50 Index", "BUY", 60, 0.002, 0.003, 15])
                w.writerow(["2026-12-01T11:00:00Z", "EURUSD", "SELL", 60, 0.001, 0.0015, 30])
                w.writerow(["bad", "EURUSD", "SELL", 60, 0.1, 0.15, 30])
            rows = sb.load_signals_csv(p)
        self.assertEqual(len(rows), 2)
        self.assertEqual(sb.to_deriv(rows[0]["symbol"]), "R_50")
        self.assertAlmostEqual(rows[1]["sl_pct"], 0.001)

    def test_replay_random_signals_not_cleared(self):
        d = minute_data()
        rng = np.random.default_rng(1)
        ep = d["epoch"]
        rows = [{"epoch": float(ep[i]), "symbol": "EURUSD", "side": 1, "sl_pct": 0.001, "tp_pct": 0.0015, "hold": 30}
                for i in np.sort(rng.choice(np.arange(500, len(ep) - 100), 300, replace=False))]
        res = sb.replay(rows, fetcher=lambda s, p: d, cache_dir=tempfile.mkdtemp(), progress=lambda *_: None)
        self.assertEqual(len(res["groups"]), 1)
        g = res["groups"][0]
        self.assertGreater(g["n"], 200)                    # overlapping signals are dropped
        self.assertLessEqual(g["n"], 300)
        self.assertNotEqual(g["verdict"], "CLEARED")      # entries chosen at random cannot beat random entries
        self.assertIn("SIGNAL REPLAY", sb.format_replay(res))

    def test_replay_lookahead_signals_cleared(self):
        # signals fired only where the next 30 minutes really go up: must clear
        d = minute_data(seed=9)
        ep, c = d["epoch"], d["close"]
        idx = [i for i in range(500, len(ep) - 100, 40) if c[i + 30] > c[i] * 1.0012][:400]
        rows = [{"epoch": float(ep[i]), "symbol": "EURUSD", "side": 1, "sl_pct": 0.004, "tp_pct": 0.0015, "hold": 30}
                for i in idx]
        self.assertGreater(len(rows), 100)
        res = sb.replay(rows, fetcher=lambda s, p: d, cache_dir=tempfile.mkdtemp(), progress=lambda *_: None)
        self.assertEqual(res["groups"][0]["verdict"], "CLEARED")

    def test_too_few(self):
        d = minute_data()
        ep = d["epoch"]
        rows = [{"epoch": float(ep[i]), "symbol": "EURUSD", "side": 1, "sl_pct": 0.001, "tp_pct": 0.0015, "hold": 30}
                for i in range(1000, 1500, 25)]
        res = sb.replay(rows, fetcher=lambda s, p: d, cache_dir=tempfile.mkdtemp(), progress=lambda *_: None)
        self.assertEqual(res["groups"][0]["verdict"], "TOO FEW SIGNALS")

    def test_signal_before_history_is_skipped(self):
        d = minute_data(3000)
        rows = [{"epoch": float(d["epoch"][0]) - 99999, "symbol": "EURUSD", "side": 1, "sl_pct": 0.001,
                 "tp_pct": 0.0015, "hold": 30}]
        res = sb.replay(rows, fetcher=lambda s, p: d, cache_dir=tempfile.mkdtemp(), progress=lambda *_: None)
        self.assertEqual(res["groups"], [])
        self.assertTrue(res["notes"])

    def test_null_stop_target_hold_only_and_overlap(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "s.csv")
            with open(p, "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["created_at", "symbol", "action", "confidence", "sl_pct", "tp_pct", "optimal_hold_mins"])
                w.writerow(["2026-04-19 03:23:26.237261+00", "BOOM1000", "BUY", 85, "null", "null", 5])
                w.writerow(["2026-04-19 03:24:26.237261+00", "BOOM1000", "BUY", 85, "null", "null", 5])
            rows = sb.load_signals_csv(p)
        self.assertEqual(len(rows), 2)
        self.assertIsNone(rows[0]["sl_pct"])
        d = minute_data()
        ep = d["epoch"]
        rows = [{"epoch": float(ep[i]), "symbol": "BOOM1000", "side": 1, "sl_pct": None, "tp_pct": None, "hold": 5}
                for i in range(1000, 1000 + 2 * 150, 2)]          # every 2 minutes: overlapping
        res = sb.replay(rows, fetcher=lambda s, p: d, cache_dir=tempfile.mkdtemp(), progress=lambda *_: None)
        g = res["groups"][0]
        self.assertLess(g["n"], 75)
        self.assertGreater(g["dropped_overlap"], 0)
        self.assertEqual(g["mode"], "hold")
        self.assertIn("hold-only", sb.format_replay(res))

    def test_bh(self):
        self.assertEqual(sb.benjamini_hochberg([0.001, 0.2, 0.9]), [True, False, False])

    def test_check_signal_text(self):
        d = minute_data()
        out = sb.check_signal(sb.parse_signal_text(MSG), d=d, status=None)
        self.assertIn("NOT CLEARED (no record)", out)
        self.assertIn("win rate needed to break even", out)
        status = {"made": "x", "groups": [{"symbol": "frxEURUSD", "side": "BUY", "n": 150, "win": 0.5, "exp_bps": 1.0,
                                           "rand_bps": -1.0, "p": 0.01, "verdict": "CLEARED"}]}
        out = sb.check_signal(sb.parse_signal_text(MSG), d=d, status=status)
        self.assertIn("VERDICT: CLEARED", out)

    def test_bot_routes_signal(self):
        r = bot.handle(MSG, 5, {5}, lambda t: "x", run_signal=lambda t: "SIGNAL OK")
        self.assertEqual(r, ["SIGNAL OK"])
        r = bot.handle(MSG, 6, {5}, lambda t: "x", run_signal=lambda t: "SIGNAL OK")
        self.assertIn("Not allowed", r[0])
        r = bot.handle("TIMI SIGNAL junk", 5, {5}, lambda t: "x", run_signal=lambda t: None)
        self.assertIn("could not read", r[0])

    def test_channel_post_goes_to_allowed_chats(self):
        sent = []

        class Api:
            def __init__(self):
                self.n = 0

            def call(self, method, payload, timeout=70):
                if method == "getUpdates":
                    return {"result": [{"update_id": 1, "channel_post": {"text": MSG, "chat": {"id": -100}}}]}
                sent.append(payload)
                return {}
        orig = sb.check_message
        sb.check_message = lambda text, pages=6: "CHECKED"
        try:
            bot.run("t", {5}, api=Api(), max_loops=1)
        finally:
            sb.check_message = orig
        self.assertEqual([p["chat_id"] for p in sent], [5])
        self.assertEqual(sent[0]["text"], "CHECKED")


if __name__ == "__main__":
    unittest.main()
