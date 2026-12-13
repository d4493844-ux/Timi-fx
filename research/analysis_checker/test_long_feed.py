import io
import os
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import candles, clock_study as cl, long_feed as lf  # noqa: E402

JST = timezone(timedelta(hours=9))


def fake_feed(start=datetime(2018, 1, 1, tzinfo=timezone.utc), days=730, gran=300, vol_bps=1.5, seed=1,
              price=110.0, gotobi_bps=0.0, east_bps_hour=0.0, rest_bps_hour=0.0, weekends=False):
    """Bars stamped at their open, weekdays only unless weekends=True. Optional planted effects:
    gotobi_bps added across the 415 minutes before 09:55 JST on gotobi days; a per-hour drift in the
    eastern block 01:00-08:00 UTC and another in the rest of the day."""
    n = int(days * 86400 / gran)
    e = start.timestamp() + np.arange(n) * gran
    rng = np.random.default_rng(seed)
    r = rng.normal(0, vol_bps / 1e4, n)
    close_t = e + gran
    hour = ((close_t - 1) // 3600 % 24).astype(int)
    per_bar = gran / 3600.0
    east = (hour >= 1) & (hour < 8)
    r += np.where(east, east_bps_hour, rest_bps_hour) * per_bar / 1e4
    if gotobi_bps:
        cal = lf.JapanCalendar()
        d = datetime.fromtimestamp(e[0], JST).date()
        end = datetime.fromtimestamp(e[-1], JST).date()
        per = gotobi_bps / 1e4 / (lf.GOTOBI_PRE * 60 / gran)
        while d <= end:
            if cal.is_gotobi(d):
                t = datetime(d.year, d.month, d.day, 9, 55, tzinfo=JST).timestamp()
                m = (close_t > t - lf.GOTOBI_PRE * 60) & (close_t <= t)
                r[m] += per
            d += timedelta(days=1)
    c = price * np.exp(np.cumsum(r))
    o = np.concatenate([[price], c[:-1]])
    d = {"epoch": e, "open": o, "high": np.maximum(o, c), "low": np.minimum(o, c), "close": c}
    if not weekends:
        wd = ((e // 86400).astype(int) + 3) % 7
        keep = wd < 5
        d = {k: v[keep] for k, v in d.items()}
    return d


def histdata_text(d):
    """The HistData ASCII M1 layout: EST with no daylight saving."""
    lines = []
    for t, o, h, lo, c in zip(d["epoch"], d["open"], d["high"], d["low"], d["close"]):
        s = datetime.fromtimestamp(t - lf.EST_NO_DST, timezone.utc).strftime("%Y%m%d %H%M%S")
        lines.append(f"{s};{o:.6f};{h:.6f};{lo:.6f};{c:.6f};0")
    return "\n".join(lines) + "\n"


def write_histdata(folder, symbol, d):
    years = np.array([datetime.fromtimestamp(t, timezone.utc).year for t in d["epoch"]])
    for y in np.unique(years):
        m = years == y
        part = {k: v[m] for k, v in d.items()}
        path = os.path.join(folder, f"HISTDATA_COM_ASCII_{symbol}_M1{y}.zip")
        with zipfile.ZipFile(path, "w") as z:
            z.writestr(f"DAT_ASCII_{symbol}_M1_{y}.csv", histdata_text(part))
            z.writestr(f"DAT_ASCII_{symbol}_M1_{y}.txt", "status report, not prices")


class Calendar(unittest.TestCase):
    def test_rules_reproduce_the_existing_holiday_list(self):
        """clock_study carries a hand list for 2025-2027; the rules must give exactly the same days."""
        mine = {d.isoformat() for y in (2025, 2026, 2027) for d in lf.jp_national_holidays(y)}
        self.assertEqual(mine, cl.JP_HOLIDAYS)

    def test_known_holidays_in_older_years(self):
        known = {date(2000, 1, 10): "Coming of Age moved to a Monday", date(2001, 12, 24): "substitute",
                 date(2002, 7, 20): "Marine Day still fixed", date(2009, 9, 22): "citizens' holiday",
                 date(2019, 5, 1): "enthronement", date(2019, 10, 22): "enthronement ceremony",
                 date(2020, 7, 24): "Olympic Sports Day", date(2021, 8, 9): "substitute for Mountain Day",
                 date(2009, 5, 6): "substitute after Golden Week Sunday"}
        for d, why in known.items():
            self.assertIn(d, lf.jp_national_holidays(d.year), why)
        self.assertNotIn(date(2019, 12, 23), lf.jp_national_holidays(2019), "no Emperor's birthday in 2019")
        self.assertNotIn(date(2020, 10, 12), lf.jp_national_holidays(2020), "Sports Day moved to July")

    def test_bank_closures_are_not_business_days(self):
        cal = lf.JapanCalendar()
        for d in (date(2015, 12, 31), date(2016, 1, 4) - timedelta(days=1)):
            self.assertFalse(cal.is_business_day(d))

    def test_gotobi_rolls_back_to_the_previous_business_day(self):
        cal = lf.JapanCalendar()
        g = cal.gotobi_days(2026, 1)
        self.assertIn(date(2026, 1, 9), g, "the 10th is a Saturday")
        self.assertIn(date(2026, 1, 5), g)
        self.assertIn(date(2026, 1, 30), g, "month end on a Saturday")
        dec = cal.gotobi_days(2015, 12)
        self.assertIn(date(2015, 12, 30), dec, "31 December is a bank closure")


class Loading(unittest.TestCase):
    def test_histdata_line_is_est_without_daylight_saving(self):
        d = lf.parse_histdata("20120201 000000;1.306600;1.306600;1.306560;1.306560;0\n"
                              "20120701 000000;1.2;1.2;1.2;1.2;0\n")
        self.assertEqual(datetime.fromtimestamp(d["epoch"][0], timezone.utc).hour, 5)
        self.assertEqual(datetime.fromtimestamp(d["epoch"][1], timezone.utc).hour, 5, "no summer shift")
        self.assertAlmostEqual(d["close"][0], 1.30656)

    def test_dukascopy_gmt_export_and_local_refused(self):
        txt = "Gmt time,Open,High,Low,Close,Volume\n02.01.2010 03:04:00.000,90.1,90.2,90.0,90.15,12\n"
        d = lf.parse_dukascopy_csv(txt)
        u = datetime.fromtimestamp(d["epoch"][0], timezone.utc)
        self.assertEqual((u.year, u.month, u.day, u.hour, u.minute), (2010, 1, 2, 3, 4))
        with self.assertRaises(ValueError):
            lf.parse_dukascopy_csv(txt.replace("Gmt time", "Local time"))

    def test_folder_loads_zips_skips_status_files_and_other_symbols(self):
        d = fake_feed(days=40, gran=900)
        with tempfile.TemporaryDirectory() as tmp:
            write_histdata(tmp, "USDJPY", d)
            write_histdata(tmp, "EURUSD", fake_feed(days=5, gran=900, price=1.1))
            got = lf.load_feed("USDJPY", tmp, cache_dir=tmp)
            self.assertEqual(len(got["epoch"]), len(d["epoch"]))
            np.testing.assert_allclose(got["epoch"], d["epoch"])
            again = lf.load_feed("USDJPY", tmp, cache_dir=tmp)          # from the cache
            np.testing.assert_allclose(again["close"], got["close"])

    def test_overlapping_files_are_deduplicated(self):
        d = fake_feed(days=10, gran=900)
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("DAT_ASCII_USDJPY_M1_2018.zip", "DAT_ASCII_USDJPY_M1_201801.zip"):
                with zipfile.ZipFile(os.path.join(tmp, name), "w") as z:
                    z.writestr(name.replace(".zip", ".csv"), histdata_text(d))
            got = lf.load_feed("USDJPY", tmp, cache_dir=tmp)
            self.assertEqual(len(got["epoch"]), len(d["epoch"]))

    def test_inventory_names_missing_years(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_histdata(tmp, "USDJPY", fake_feed(days=20, gran=900))
            with redirect_stdout(io.StringIO()):
                txt = lf.inventory(tmp, now_year=2019, cache_dir=tmp)
            self.assertIn("missing years: [2000", txt)
            self.assertIn("XAUUSD: 0 file(s)", txt)


class Gotobi(unittest.TestCase):
    def test_planted_gotobi_flow_is_found(self):
        d = fake_feed(days=1100, gotobi_bps=10.0, seed=4)
        r = lf.gotobi_study(lf.close_times(d), d["close"], lf.JapanCalendar(), [(2018, 2019), (2020, 2030)],
                            rt_bps=0.8, null=False)
        sp = r["full"]["split"]
        self.assertGreater(sp["t"], 3.0)
        self.assertAlmostEqual(sp["diff"], 10.0, delta=3 * sp["se"])
        self.assertLess(sp["floor"], 10.0)
        self.assertTrue(lf.gotobi_verdict(r, target=8.0).startswith("CANDIDATE"))

    def test_no_flow_gives_a_null_with_its_floor(self):
        d = fake_feed(days=1100, seed=5)
        r = lf.gotobi_study(lf.close_times(d), d["close"], lf.JapanCalendar(), [(2018, 2030)], rt_bps=0.8)
        sp = r["full"]["split"]
        self.assertLess(abs(sp["t"]), 3.0)
        txt = lf.format_gotobi(r, target=8.0)
        self.assertIn("floor", txt)
        self.assertIn("NO EFFECT", txt)
        self.assertIn("random windows", txt)

    def test_floor_shrinks_with_the_square_root_of_the_sample(self):
        cal = lf.JapanCalendar()
        short = fake_feed(days=360, seed=6)
        long_ = fake_feed(days=1440, seed=6)
        f1 = lf.gotobi_study(lf.close_times(short), short["close"], cal, [], 0.8, null=False)["full"]["split"]
        f4 = lf.gotobi_study(lf.close_times(long_), long_["close"], cal, [], 0.8, null=False)["full"]["split"]
        self.assertAlmostEqual(f1["floor"] / f4["floor"], 2.0, delta=0.45)

    def test_underpowered_sample_says_so(self):
        d = fake_feed(days=200, seed=7, vol_bps=4.0)
        r = lf.gotobi_study(lf.close_times(d), d["close"], lf.JapanCalendar(), [], 0.8, null=False)
        self.assertTrue(lf.gotobi_verdict(r, target=1.8).startswith("UNDERPOWERED"))

    def test_weekends_and_bank_holidays_are_skipped(self):
        d = fake_feed(days=30, weekends=True, start=datetime(2016, 12, 20, tzinfo=timezone.utc))
        rows = lf.gotobi_rows(lf.close_times(d), d["close"], lf.JapanCalendar())
        days = {r["date"] for r in rows}
        for skip in (date(2016, 12, 23), date(2016, 12, 31), date(2017, 1, 2), date(2017, 1, 3),
                     date(2016, 12, 24)):
            self.assertNotIn(skip, days)
        self.assertIn(date(2016, 12, 22), days)

    def test_eras_split_the_rows(self):
        d = fake_feed(days=1100, seed=8)
        r = lf.gotobi_study(lf.close_times(d), d["close"], lf.JapanCalendar(), lf.parse_eras("2018-2019,2020-2030"),
                            0.8, null=False)
        self.assertEqual([x[0] for x in r["eras"]], ["2018-2019", "2020-2020"])
        self.assertEqual(sum(b["n"] for _, b in r["eras"]), r["full"]["n"])


class Gold(unittest.TestCase):
    def test_planted_hat_shape_is_found_and_priced(self):
        d = fake_feed(days=900, seed=9, price=1800.0, vol_bps=2.0, east_bps_hour=2.0, rest_bps_hour=-0.6)
        r = lf.gold_study(d, [(2018, 2019), (2020, 2030)], rt_bps=1.0)
        p = r["pooled"]
        self.assertGreater(p["t"], 3.0)
        self.assertAlmostEqual(p["diff_bps"], 2.6, delta=0.8)
        self.assertAlmostEqual(r["block"]["mean"], 14.0, delta=3.0)
        txt = lf.format_gold(r, target=1.4)
        self.assertIn("POOLED CONTRAST", txt)
        self.assertIn("at +50% spread", txt)
        self.assertEqual(len(r["eras"]), 2)

    def test_flat_gold_is_a_null(self):
        d = fake_feed(days=900, seed=10, price=1800.0, vol_bps=2.0)
        r = lf.gold_study(d, [], rt_bps=1.0)
        self.assertLess(abs(r["pooled"]["t"]), 3.0)
        self.assertTrue(lf.gold_verdict(r, target=1.4).startswith(("NO SHAPE", "UNDERPOWERED")))


class Transfer(unittest.TestCase):
    def setUp(self):
        self.feed = fake_feed(days=200, gran=60, seed=11, vol_bps=0.8)
        f15 = candles.resample(self.feed, 900)
        rng = np.random.default_rng(12)
        noisy = f15["close"] * np.exp(rng.normal(0, 0.3e-4, len(f15["close"])))
        self.deriv = dict(f15, close=noisy)

    def test_same_market_transfers_at_lag_zero(self):
        tr = lf.transfer_check(self.feed, self.deriv)
        self.assertTrue(tr["passes"], tr["lag0"])
        self.assertEqual(tr["best_lag"], 0)
        self.assertIn("TRANSFERS", lf.format_transfer("USDJPY", "frxUSDJPY", tr, None))

    def test_a_clock_offset_is_caught(self):
        shifted = dict(self.deriv, epoch=self.deriv["epoch"] + 3600)
        tr = lf.transfer_check(self.feed, shifted)
        self.assertFalse(tr["passes"])
        self.assertEqual(tr["best_lag"] * 15, -60)
        self.assertIn("WARNING", lf.format_transfer("USDJPY", "frxUSDJPY", tr, None))

    def test_an_unrelated_series_does_not_transfer(self):
        other = fake_feed(days=200, gran=900, seed=99)
        tr = lf.transfer_check(self.feed, other)
        self.assertFalse(tr["passes"])

    def test_window_agreement_on_shared_days(self):
        wa = lf.window_agreement(self.feed, self.deriv, lf.JapanCalendar())
        self.assertTrue(wa["ok"])
        self.assertGreater(wa["corr"], 0.95)


class Wiring(unittest.TestCase):
    def test_spread_from_pips_and_override(self):
        bps, src = lf.spread_bps("USDJPY", 150.0, {})
        self.assertAlmostEqual(bps, 1.2 * 0.01 / 150.0 * 1e4)
        self.assertIn("COST_PIPS", src)
        self.assertEqual(lf.spread_bps("XAUUSD", 4000.0, {"XAUUSD": 1.1})[0], 1.1)
        self.assertEqual(lf.parse_spreads(["usdjpy=0.9"]), {"USDJPY": 0.9})

    def test_end_to_end_without_deriv(self):
        with tempfile.TemporaryDirectory() as tmp:
            feed_dir = os.path.join(tmp, "histdata")
            os.makedirs(feed_dir)
            write_histdata(feed_dir, "USDJPY", fake_feed(days=420, seed=13))
            write_histdata(feed_dir, "XAUUSD", fake_feed(days=420, seed=14, price=1800.0, vol_bps=2.0))
            old = lf.DATA_DIR
            lf.DATA_DIR = tmp
            try:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    lf.main(["--feed-dir", feed_dir, "--no-deriv", "--eras", "2018-2018,2019-2030"])
            finally:
                lf.DATA_DIR = old
            out = buf.getvalue()
        for want in ("GOTOBI SPLIT", "GOLD HOUR OF DAY", "floor", "BY ERA", "COST", "trial"):
            self.assertIn(want, out)
        self.assertNotIn("TRANSFER CHECK", out)

    def test_reads_only(self):
        """The module asks for candles and nothing else: no order words anywhere in it."""
        with open(lf.__file__) as f:
            src = f.read().lower()
        for word in ('"buy"', '"sell"', "proposal", "authorize", "websocket"):
            self.assertNotIn(word, src)


if __name__ == "__main__":
    unittest.main()
