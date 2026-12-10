import asyncio
import os
import sys
import tempfile
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import bot, candles, deriv_history, engine, indicators as ind, parser, report  # noqa: E402
from null_engine.calibrate import simulate_prices  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def ohlc_from_prices(px, tf=900, seed=0):
    px = np.asarray(px, float) / 90.0           # about 1.1
    rng = np.random.default_rng(seed)
    o = np.concatenate([[px[0]], px[:-1]])
    wick = np.abs(rng.normal(0, 0.0003, len(px)))
    return {"epoch": 1_700_000_000.0 + tf * np.arange(len(px)), "open": o,
            "high": np.maximum(o, px) + wick, "low": np.minimum(o, px) - wick, "close": px}


SETUP = """PAIR: EURUSD
TIMEFRAME: 15M
SIDE: BUY
ENTRY: 1.1467
STOP: 1.1367
TARGET:
VALID_FOR: an hour
TREND: EMA
MOMENTUM: (RSI)
STRUCTURE: (breakout of n-bar high, breakout of n-bar low, pullback to EMA(n), range edge, or NONE)
VOLATILITY: (ATR(14) expanding, ATR(14) contracting, or NONE)
EVENT: (free text)
"""


class Parser(unittest.TestCase):
    def test_as_sent_is_rejected_with_clear_reasons(self):
        s = parser.parse_template(SETUP.replace("15M", "(15M, 1H, 4H or 1D)").replace("1.1367", "1.1567"))
        text = " ".join(s.errors)
        self.assertIn("TIMEFRAME", text)
        self.assertIn("stop must be below", text)

    def test_corrected_parses_with_assumptions(self):
        s = parser.parse_template(SETUP)
        self.assertEqual(s.errors, [])
        self.assertEqual((s.pair, s.tf, s.side, s.valid_bars), ("EURUSD", "15M", 1, 4))
        self.assertAlmostEqual(s.stop_distance, 0.01)
        self.assertAlmostEqual(s.target_distance, 0.02)
        self.assertEqual(s.trend, {"kind": "ema", "n": 50, "dir": 1})
        self.assertEqual(s.momentum, {"kind": "rsi", "n": 14, "level": 50.0, "dir": 1})
        self.assertIsNone(s.structure)
        self.assertTrue(any("TARGET was blank" in a for a in s.assumptions))

    def test_sell_and_explicit_values(self):
        s = parser.parse_template("""PAIR: usd/jpy
TIMEFRAME: 1H
SIDE: SELL
ENTRY: 150.00
STOP: 150.50
TARGET: 149.00
VALID_FOR: 3 hours
TREND: below EMA(100)
MOMENTUM: RSI(7) below 40
STRUCTURE: breakout of 30-bar low
VOLATILITY: ATR(14) expanding""")
        self.assertEqual(s.errors, [])
        self.assertAlmostEqual(s.pip, 0.01)
        self.assertEqual(s.valid_bars, 3)
        self.assertEqual(s.trend["n"], 100)
        self.assertEqual(s.momentum, {"kind": "rsi", "n": 7, "level": 40.0, "dir": -1})
        self.assertEqual(s.structure, {"kind": "breakout_low", "n": 30})
        self.assertEqual(s.volatility, {"kind": "atr", "n": 14, "dir": 1})

    def test_valid_for_phrases(self):
        f = parser.parse_valid_hours
        self.assertEqual(f("an hour"), 1.0)
        self.assertEqual(f("48"), 48.0)
        self.assertEqual(f("90 minutes"), 1.5)
        self.assertEqual(f("2 hrs"), 2.0)
        self.assertEqual(f("half an hour"), 0.5)
        self.assertIsNone(f("soon"))

    def test_no_testable_condition_is_an_error(self):
        s = parser.parse_template(SETUP.replace("TREND: EMA", "TREND: NONE").replace("MOMENTUM: (RSI)", "MOMENTUM: NONE"))
        self.assertTrue(any("No testable condition" in e for e in s.errors))


class Indicators(unittest.TestCase):
    def test_ranges_and_causality(self):
        px = simulate_prices(500, 0.1, 1)
        d = ohlc_from_prices(px)
        r = ind.rsi(d["close"], 14)
        self.assertTrue(np.nanmin(r) >= 0 and np.nanmax(r) <= 100)
        a = ind.atr(d["high"], d["low"], d["close"], 14)
        self.assertTrue(np.nanmin(a) > 0)
        e_full = ind.ema(d["close"], 20)
        e_part = ind.ema(d["close"][:300], 20)
        self.assertTrue(np.allclose(e_full[:300], e_part))
        r_part = ind.rsi(d["close"][:300], 14)
        self.assertTrue(np.allclose(r[:300], r_part, equal_nan=True))

    def test_prior_max_excludes_current_bar(self):
        x = np.array([1, 2, 3, 10, 4, 5.0])
        out = ind.prior_max(x, 3)
        self.assertTrue(np.isnan(out[2]))
        self.assertEqual(out[3], 3.0)
        self.assertEqual(out[4], 10.0)


class Simulation(unittest.TestCase):
    def d(self, o, h, l, c):
        n = len(o)
        return {k: np.array(v, float) for k, v in
                (("open", o), ("high", h), ("low", l), ("close", c))} | {"epoch": 900.0 * np.arange(n)}

    def test_stop_target_time_and_tie(self):
        # signal bar 0, entry = open of bar 1 = 100
        o = [100, 100, 100, 100, 100]
        c = [100, 100.2, 100.1, 100.3, 100.4]
        cases = {
            "target": ([100, 101.2, 100.2, 100.2, 100.2], [100, 99.9, 99.9, 99.9, 99.9], 1, 1.0),
            "stop": ([100, 100.2, 100.2, 100.2, 100.2], [100, 99.0, 99.9, 99.9, 99.9], 0, -1.0),
            "time": ([100, 100.3, 100.3, 100.4, 100.4], [100, 99.9, 99.9, 99.9, 99.9], 2, None),
            "tie": ([100, 101.2, 100.2, 100.2, 100.2], [100, 98.8, 99.9, 99.9, 99.9], 0, -1.0),
        }
        for name, (h, l, kind, pnl) in cases.items():
            r = engine.simulate(self.d(o, h, l, c), [0], +1, 1.0, 1.0, 3, 0.0)
            self.assertEqual(int(r["kind"][0]), kind, name)
            if pnl is not None:
                self.assertAlmostEqual(float(r["gross"][0]), pnl, msg=name)
        # time exit pays the close of the last bar in the window (bar 3 close 100.3)
        r = engine.simulate(self.d(o, cases["time"][0], cases["time"][1], c), [0], +1, 1.0, 1.0, 3, 0.05)
        self.assertAlmostEqual(float(r["net"][0]), 0.3 - 0.05)

    def test_sell_is_mirrored(self):
        o = [100, 100, 100, 100]
        h = [100, 100.2, 100.2, 100.2]
        l = [100, 98.8, 99.9, 99.9]
        c = [100, 99.0, 99.5, 99.5]
        r = engine.simulate(self.d(o, h, l, c), [0], -1, 1.0, 1.0, 2, 0.0)
        self.assertEqual(int(r["kind"][0]), 1)
        self.assertAlmostEqual(float(r["gross"][0]), 1.0)

    def test_sequential_trades_never_overlap(self):
        signals = np.array([10, 11, 12, 20, 21, 30])
        exits = np.array([14, 15, 16, 24, 25, 34])
        picked = engine.pick_sequential(signals, exits)
        self.assertEqual(list(signals[picked]), [10, 20, 30])


class Statistics(unittest.TestCase):
    def setUp(self):
        self.s = parser.parse_template(SETUP)

    def test_noise_is_rarely_supported(self):
        hits = 0
        n = 20
        for k in range(n):
            d = ohlc_from_prices(simulate_prices(8000, 0.0, 4000 + k), seed=k)
            r = engine.run_check(self.s, d, n_sims=1000, seed=k)
            hits += r["verdict"] == "SUPPORTED"
        self.assertLessEqual(hits / n, 0.20, f"false alarms {hits}/{n}")

    def test_planted_momentum_is_found(self):
        d = ohlc_from_prices(simulate_prices(14000, 0.30, 11))
        r = engine.run_check(self.s, d, n_sims=2000)
        self.assertGreater(r["expectancy_pips"], 0)
        self.assertLess(r["p_value"], 0.05)
        self.assertEqual(r["verdict"], "SUPPORTED")

    def test_short_history_gives_too_few(self):
        d = ohlc_from_prices(simulate_prices(400, 0.0, 3))
        r = engine.run_check(self.s, d, n_sims=200)
        self.assertEqual(r["verdict"], "TOO FEW TRADES")
        self.assertIn("TOO FEW CASES", report.format_result(self.s, r))

    def test_report_mentions_wide_stop(self):
        d = ohlc_from_prices(simulate_prices(8000, 0.0, 9))
        wide = parser.parse_template(SETUP.replace("1.1367", "1.0367"))   # stop 1100 pips away
        text = report.format_result(wide, engine.run_check(wide, d, n_sims=500))
        self.assertIn("almost never touched", text)
        self.assertIn("time limit", text)


class Candles(unittest.TestCase):
    def test_resample_one_minute_to_15m(self):
        n = 15 * 40
        px = np.linspace(1.0, 1.1, n)
        d = {"epoch": 60.0 * np.arange(n) + 900 * 1000, "open": px, "high": px + 0.001,
             "low": px - 0.001, "close": px}
        r = candles.resample(d, 900)
        self.assertEqual(len(r["close"]), 39)  # last bucket dropped
        self.assertAlmostEqual(r["open"][0], px[0])
        self.assertAlmostEqual(r["close"][0], px[14])
        self.assertAlmostEqual(r["high"][0], px[14] + 0.001)

    def test_csv_roundtrip(self):
        d = ohlc_from_prices(simulate_prices(50, 0.0, 1))
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "x.csv")
            candles.save_ohlc_csv(p, d)
            back = candles.load_ohlc_csv(p)
            self.assertTrue(np.allclose(back["close"], d["close"]))


class DerivHistory(unittest.TestCase):
    def test_paging_walks_backwards_and_dedupes(self):
        total = 12000
        data = [{"epoch": 1000 + 900 * i, "open": 1, "high": 1, "low": 1, "close": 1} for i in range(total)]
        ends = []

        async def fetch_page(end):
            ends.append(end)
            hi = total if end == "latest" else (end - 1000) // 900 + 1
            lo = max(0, hi - 5000)
            return data[lo:hi]
        out = asyncio.run(deriv_history.collect(fetch_page, pages=6))
        self.assertEqual(len(out), total)                   # kept paging until nothing older came back
        self.assertEqual(ends[0], "latest")
        self.assertEqual(len(ends), 4)
        self.assertTrue(all(out[i]["epoch"] < out[i + 1]["epoch"] for i in range(len(out) - 1)))

    def test_cache_used_then_stale_fallback(self):
        calls = []
        d = ohlc_from_prices(simulate_prices(300, 0.0, 2))

        def fetcher(pair, tf, pages):
            calls.append(pair)
            return d
        with tempfile.TemporaryDirectory() as t:
            deriv_history.ensure_candles("EURUSD", "15M", cache_dir=t, fetcher=fetcher)
            deriv_history.ensure_candles("EURUSD", "15M", cache_dir=t, fetcher=fetcher)
            self.assertEqual(len(calls), 1)  # second call came from the cache

            def broken(pair, tf, pages):
                raise RuntimeError("offline")
            import time
            _, note = deriv_history.ensure_candles("EURUSD", "15M", cache_dir=t, fetcher=broken,
                                                   now=time.time() + 99999)
            self.assertIn("saved copy", note)


class Bot(unittest.TestCase):
    def test_handle_rules(self):
        ok = lambda t: "RESULT"
        self.assertIn("chat id is 5", bot.handle("/id", 5, set(), ok)[0])
        self.assertIn("Not allowed", bot.handle("/template", 5, {9}, ok)[0])
        self.assertTrue(bot.handle("/template", 9, {9}, ok)[0].startswith("PAIR:"))
        self.assertEqual(bot.handle("PAIR: EURUSD\nSIDE: BUY", 9, {9}, ok), ["RESULT"])
        boom = lambda t: (_ for _ in ()).throw(RuntimeError("x"))
        self.assertIn("failed", bot.handle("PAIR: EURUSD", 9, {9}, boom)[0])

    def test_long_reply_is_split(self):
        parts = bot.chunks("line\n" * 2000, limit=3900)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p) <= 3900 for p in parts))

    def test_run_loop_with_fake_api(self):
        sent = []

        class Api:
            def __init__(self):
                self.n = 0

            def call(self, method, payload, timeout=70):
                if method == "getUpdates":
                    self.n += 1
                    if self.n > 1:
                        return {"result": []}
                    return {"result": [
                        {"update_id": 1, "message": {"chat": {"id": 9}, "text": "/template"}},
                        {"update_id": 2, "message": {"chat": {"id": 77}, "text": "PAIR: EURUSD"}},
                        {"update_id": 3, "message": {"chat": {"id": 9}, "text": "PAIR: EURUSD"}}]}
                sent.append((payload["chat_id"], payload["text"]))
                return {"ok": True}
        bot.run("t", {9}, run_check=lambda t: "CHECKED", api=Api(), max_loops=2)
        texts = [x[1] for x in sent]
        self.assertTrue(any(t.startswith("PAIR:") for t in texts))
        self.assertIn("CHECKED", texts)
        self.assertTrue(any(c == 77 and "Not allowed" in t for c, t in sent))


if __name__ == "__main__":
    unittest.main(verbosity=2)
