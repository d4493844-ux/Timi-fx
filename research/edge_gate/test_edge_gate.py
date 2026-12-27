"""Quick checks: python3 -m unittest test_edge_gate"""
import unittest
import numpy as np
import pandas as pd
import sessions, gates, candidates as C


class T(unittest.TestCase):
    def test_rollovers(self):
        e = pd.to_datetime(["2016-01-04 20:55", "2016-01-06 20:55", "2016-01-08 20:55", "2016-01-08 14:00"], utc=True)
        x = pd.to_datetime(["2016-01-05 14:30", "2016-01-07 14:30", "2016-01-11 14:30", "2016-01-08 19:00"], utc=True)
        self.assertEqual(list(sessions.count_rollovers(e, x, "XAUUSD")), [1, 3, 1, 0])
        self.assertEqual(list(sessions.count_rollovers(e, x, "US100")), [1, 1, 3, 0])

    def test_holm(self):
        np.testing.assert_allclose(gates.holm([0.01, 0.04, 0.03]), [0.03, 0.06, 0.06])

    def test_ibs_uses_no_future(self):
        # a day whose last 5 minutes jump up must still be judged on the 15:55 picture
        idx = pd.date_range("2016-03-01 14:30", "2016-03-01 20:55", freq="5min", tz="UTC")
        px = np.linspace(100, 90, len(idx)); px[-1] = 200
        b = pd.DataFrame({"open": px, "high": px, "low": px, "close": px, "volume": 1}, index=idx)
        d = C.daily_us100_cash(b)
        self.assertLess(d.iloc[0]["sig_close"], 91)
        self.assertEqual(d.iloc[0]["entry_px"], 200)


if __name__ == "__main__":
    unittest.main()
