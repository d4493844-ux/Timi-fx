import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import halfway_line as hl  # noqa: E402

HEAD = "time,event,symbol,side,lots,price,sl,tp,spread,note\n"


def line_pair(i, adv, pnl):
    t = f"2026.12.31 {10 + i // 60:02d}:{i % 60:02d}:00"
    h = (f"{t},halfway,Boom 500 Index,SELL,,,,,ticket={i} position={i} age_min=4.0 profit_r=0.38 "
         f"tp_r=0.75 conf=60 risk_m=0.6 adv_spikes={adv} adv_spike_max_u=3 secs_since_spike=50 "
         f"vol_60_600=1.0 grind_u_min=0.8 spread_pts=540 hour=10 clock_min=8.3 guard_hl_min=40 "
         f"guard_life_pct=95,eq=8000\n")
    c = f"{t},close,Boom 500 Index,,,6500,,,,pnl={pnl} position={i},eq=8000\n"
    return h + c


class Halfway(unittest.TestCase):
    def test_a_planted_line_is_found_and_holds_on_later_trades(self):
        body = HEAD
        for i in range(100):
            adv = i % 4
            body += line_pair(i, adv, -5.0 if adv >= 2 else 8.0)
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as f:
            f.write(body)
        rows = hl.load(f.name)
        hl.label(rows, {})
        self.assertEqual(len(rows), 100)
        res = {r["field"]: r for r in hl.check(rows, sims=200)}
        a = res["adv_spikes"]
        self.assertEqual(a["caught"], a["turned"])
        self.assertEqual(a["touched"], 0)
        os.unlink(f.name)


if __name__ == "__main__":
    unittest.main()
