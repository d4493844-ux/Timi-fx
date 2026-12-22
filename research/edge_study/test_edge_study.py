import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from edge_study import data_sources as ds  # noqa: E402
from edge_study import study  # noqa: E402
from null_engine.calibrate import simulate_prices  # noqa: E402


class Parsing(unittest.TestCase):
    def test_binance_drops_unclosed_candle(self):
        rows = [[1000, "1", "2", "0.5", "1.5", "10", 1999, "0", 5, "0", "0", "0"],
                [2000, "1.5", "2", "1", "1.8", "10", 2999, "0", 5, "0", "0", "0"],
                [3000, "1.8", "2", "1", "1.9", "10", 9999999999999, "0", 5, "0", "0", "0"]]
        out = ds.parse_klines(rows, now_ms=5000)
        self.assertEqual(out, [(1000, 1.5), (2000, 1.8)])

    def test_ecb_pairs(self):
        text = ("Date,USD,JPY,GBP,AUD,\n2024-01-03,1.10,160.0,0.86,1.65,\n"
                "2024-01-02,1.08,158.0,0.85,N/A,\n")
        data = ds.parse_ecb_csv(text)
        self.assertEqual(sorted(data), ["2024-01-02", "2024-01-03"])
        eurusd = ds.ecb_pair_series(data, "EURUSD")
        self.assertEqual([d for d, _ in eurusd], ["2024-01-02", "2024-01-03"])
        gbpusd = dict(ds.ecb_pair_series(data, "GBPUSD"))
        self.assertAlmostEqual(gbpusd["2024-01-03"], 1.10 / 0.86)
        usdjpy = dict(ds.ecb_pair_series(data, "USDJPY"))
        self.assertAlmostEqual(usdjpy["2024-01-03"], 160.0 / 1.10)
        audjpy = dict(ds.ecb_pair_series(data, "AUDJPY"))
        self.assertEqual(list(audjpy), ["2024-01-03"])  # N/A day skipped

    def test_roundtrip_and_fingerprint(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.csv")
            ds.save_series(p, [(1, 10.0), (2, 11.0), (3, 0.0)])
            ts, c = ds.load_series(p)
            self.assertEqual(c, [10.0, 11.0])  # zero price dropped
            fp = ds.file_fingerprint(p)
            self.assertEqual(fp["rows"], 3)


class Statistics(unittest.TestCase):
    def test_bh_known_case(self):
        p = [0.001, 0.008, 0.039, 0.041, 0.042, 0.06, 0.074, 0.205, 0.5, 0.9]
        keep = study.benjamini_hochberg(p, 0.05)
        self.assertEqual(keep[:3], [True, True, False])
        self.assertFalse(any(keep[3:]))

    def test_bh_all_null(self):
        self.assertFalse(any(study.benjamini_hochberg([0.5, 0.7, 0.9], 0.1)))

    def test_placebo_keeps_returns_distribution_and_endpoints(self):
        px = simulate_prices(500, 0.3, 1)
        pl = study.placebo_closes(px, 5)
        self.assertEqual(len(pl), len(px))
        self.assertAlmostEqual(pl[-1], px[-1], places=6)  # same total return
        self.assertNotEqual(pl[100], px[100])


class EndToEnd(unittest.TestCase):
    def test_planted_found_noise_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            uni = []
            for i, phi in enumerate([0.0, 0.0, 0.25, 0.25]):
                name = f"SYN{i}_1d"
                px = simulate_prices(2500, phi, 700 + i)
                ds.save_series(os.path.join(tmp, name + ".csv"), [(k, p) for k, p in enumerate(px)])
                uni.append(dict(name=name, file=name + ".csv", source="x", symbol=name, interval="1d",
                                tf="1d", klass="syn", cost_bps=0.0))
            study.run_study(tmp, os.path.join(tmp, "res"), jobs=1, with_placebo=True, universe=uni,
                            families=["momentum"], n_sims=800)
            out = os.path.join(tmp, "res")
            stamp = os.listdir(out)[0]
            with open(os.path.join(out, stamp, "results.json")) as fh:
                res = json.load(fh)
            real = {r["series"]: r for r in res["real"]}
            self.assertTrue(os.path.exists(os.path.join(out, stamp, "summary.md")))
            planted = [real[f"SYN{i}_1d"] for i in (2, 3)]
            self.assertTrue(all(r["verdict"] == "SUPPORTED" for r in planted), planted)
            self.assertTrue(all(r["survivor"] for r in planted))
            self.assertEqual(sum(r["survivor"] for r in res["placebo"]), 0)


class FetchFlow(unittest.TestCase):
    def test_fetch_all_with_mocked_http(self):
        import io, zipfile
        def kline(i):
            t = 1_500_000_000_000 + i * 86_400_000
            return [t, "1", "2", "0.5", str(100 + i * 0.1), "10", t + 86_399_999, "0", 5, "0", "0", "0"]
        calls = []

        def fake_get(url, tries=4, timeout=40):
            calls.append(url)
            if "klines" in url:
                start = int(url.split("startTime=")[1].split("&")[0])
                first = (start - 1_500_000_000_000) // 86_400_000
                first = 0 if start <= 1_502_928_000_000 else first + 1
                n = 1000 if first == 0 else 400
                return json.dumps([kline(first + k) for k in range(n)]).encode()
            lines = ["Date,USD,JPY,GBP,"] + [f"2020-{1 + k // 28:02d}-{1 + k % 28:02d},1.1,120,0.85," for k in range(330)]
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("eurofxref-hist.csv", "\n".join(lines))
            return buf.getvalue()
        orig = ds.http_get
        ds.http_get = fake_get
        try:
            with tempfile.TemporaryDirectory() as d:
                uni = [dict(name="BTCUSDT_1d", file="BTCUSDT_1d.csv", source="binance", symbol="BTCUSDT",
                            interval="1d", tf="1d", klass="crypto", cost_bps=20),
                       dict(name="EURUSD_1d", file="EURUSD_1d.csv", source="ecb", symbol="EURUSD",
                            interval="1d", tf="1d", klass="fx", cost_bps=2.5)]
                fails = study.fetch_all(d, uni)
                self.assertEqual(fails, [])
                ts, c = ds.load_series(os.path.join(d, "BTCUSDT_1d.csv"))
                self.assertEqual(len(c), 1400)  # two pages joined, no duplicates
                ts2, c2 = ds.load_series(os.path.join(d, "EURUSD_1d.csv"))
                self.assertEqual(len(c2), 330)
        finally:
            ds.http_get = orig


if __name__ == "__main__":
    unittest.main(verbosity=2)
