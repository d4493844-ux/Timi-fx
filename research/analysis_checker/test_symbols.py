import os
import sys
import tempfile
import re
import unittest
from unittest import mock

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import contract_scan as cs, symbols as sy  # noqa: E402

# Two gateway shapes: the newer one uses underlying_symbol and plain market keys, the legacy one
# uses symbol and the *_display_name keys. Both must normalise to the same thing.
NEW = [{"underlying_symbol": "DSI10", "name": "Drift Switch Index 10", "market": "derived",
        "submarket": "drift_switch_index"},
       {"underlying_symbol": "1HZ100V", "name": "Volatility 100 (1s) Index", "market": "derived",
        "submarket": "random_index"}]
LEGACY = [{"symbol": "R_100", "display_name": "Volatility 100 Index", "market_display_name": "Derived",
           "submarket_display_name": "Continuous Indices", "exchange_is_open": 1},
          {"symbol": "SKEWSTEP_90", "display_name": "Skew Step Index 90", "market_display_name": "Derived",
           "submarket_display_name": "Skew Step Indices", "exchange_is_open": 1},
          {"symbol": "TREK_UP_100", "display_name": "Trek Up Index 100", "market_display_name": "Derived",
           "submarket_display_name": "Trek Indices", "exchange_is_open": 0},
          {"symbol": "BOOM500", "display_name": "Boom 500 Index", "market_display_name": "Derived",
           "submarket_display_name": "Crash/Boom Indices", "exchange_is_open": 1},
          {"symbol": "frxEURUSD", "display_name": "EUR/USD", "market_display_name": "Forex",
           "submarket_display_name": "Major Pairs", "exchange_is_open": 1}]


class Normalise(unittest.TestCase):
    def test_both_gateway_shapes_normalise_the_same_way(self):
        for raw in (NEW, LEGACY):
            rows = sy.normalise(raw)
            self.assertTrue(all(r["symbol"] and r["display"] for r in rows))
            self.assertTrue(all(set(r) == {"symbol", "display", "market", "submarket", "open"} for r in rows))

    def test_underlying_symbol_is_used_when_symbol_is_absent(self):
        self.assertEqual([r["symbol"] for r in sy.normalise(NEW)], ["DSI10", "1HZ100V"])

    def test_rows_without_a_code_are_dropped(self):
        self.assertEqual(sy.normalise([{"display_name": "Nameless"}]), [])

    def test_a_shut_market_is_recorded(self):
        trek = [r for r in sy.normalise(LEGACY) if r["symbol"] == "TREK_UP_100"][0]
        self.assertFalse(trek["open"])


class Tagging(unittest.TestCase):
    def test_the_untested_families_are_found_by_name(self):
        rows = sy.normalise(LEGACY + NEW)
        tagged = {r["symbol"]: sy.tag(r) for r in rows if sy.tag(r)}
        self.assertIn("SKEWSTEP_90", tagged)
        self.assertIn("TREK_UP_100", tagged)
        self.assertIn("DSI10", tagged)
        self.assertIn("asymmetric", tagged["SKEWSTEP_90"])

    def test_the_measured_families_are_marked_closed_and_not_untested(self):
        rows = {r["symbol"]: r for r in sy.normalise(LEGACY + NEW)}
        for code in ("R_100", "BOOM500", "1HZ100V"):
            self.assertTrue(sy.is_closed(rows[code]), code)
            self.assertIsNone(sy.tag(rows[code]), code)

    def test_forex_is_neither_tagged_nor_closed(self):
        eur = {r["symbol"]: r for r in sy.normalise(LEGACY)}["frxEURUSD"]
        self.assertIsNone(sy.tag(eur))
        self.assertFalse(sy.is_closed(eur))

    def test_a_submarket_name_alone_is_enough_to_tag(self):
        row = {"symbol": "X", "display": "Index 7", "market": "Derived", "submarket": "Range Break Indices"}
        self.assertIsNotNone(sy.tag(row))


class Report(unittest.TestCase):
    def test_structured_view_lists_only_untested_symbols_and_a_ready_command(self):
        txt = sy.format_list(sy.normalise(LEGACY + NEW), structured_only=True)
        self.assertIn("SKEWSTEP_90", txt)
        self.assertIn("DSI10", txt)
        self.assertNotIn("BOOM500", txt)
        self.assertIn("structure_audit.py --symbols", txt)

    def test_skew_step_is_not_swallowed_by_the_step_index_pattern(self):
        """The second collision: "step index" sits inside "Skew Step Index", which closed an untested family."""
        row = {"symbol": "X", "display": "Skew Step Index 90", "market": "Derived", "submarket": ""}
        self.assertIsNotNone(sy.tag(row))
        self.assertFalse(sy.is_closed(row))
        plain = {"symbol": "stpRNG", "display": "Step Index", "market": "Derived", "submarket": ""}
        self.assertIsNone(sy.tag(plain))
        self.assertTrue(sy.is_closed(plain))

    def test_dex_does_not_match_inside_the_word_index(self):
        """The bug these tests found: a substring test tagged every symbol, because every name ends in Index."""
        for name in ("Volatility 100 Index", "Boom 500 Index", "Step Index", "Jump 25 Index"):
            self.assertIsNone(sy.tag({"symbol": "X", "display": name, "market": "Derived", "submarket": ""}), name)
        self.assertIsNotNone(sy.tag({"symbol": "X", "display": "DEX 600 UP Index", "market": "Derived",
                                     "submarket": ""}))

    def test_structured_view_says_so_when_nothing_matches(self):
        txt = sy.format_list(sy.normalise([LEGACY[0]]), structured_only=True)
        self.assertIn("None found", txt)
        self.assertIn("--grep", txt)

    def test_full_view_groups_and_counts(self):
        txt = sy.format_list(sy.normalise(LEGACY + NEW))
        self.assertIn("ACTIVE SYMBOLS", txt)
        self.assertIn("[untested]", txt)
        self.assertIn("[closed]", txt)
        self.assertIn("Major Pairs", txt)

    def test_csv_round_trip(self):
        rows = sy.normalise(LEGACY)
        p = sy.save_csv(rows, os.path.join(tempfile.mkdtemp(), "s.csv"))
        with open(p) as f:
            body = f.read()
        self.assertIn("symbol,display,market,submarket,open", body)
        self.assertIn("BOOM500", body)
        self.assertEqual(body.count("\n"), len(rows) + 1)


if __name__ == "__main__":
    unittest.main()


class FetchShapes(unittest.TestCase):
    """The old fetch sent product_type unconditionally; the options gateway rejects that field outright,
    so a field Deriv did not want was indistinguishable from an empty account."""

    def test_falls_through_to_a_shape_the_gateway_accepts(self):
        seen = []

        def fake(req, url, timeout=25):
            seen.append(dict(req))
            if "product_type" in req:
                raise RuntimeError("InputValidationFailed: Input validation failed: product_type")
            return {"active_symbols": [{"symbol": "DSI20", "display_name": "Drift Switch 20"}]}

        with mock.patch.object(cs, "api", fake):
            rows = sy.fetch(verbose=False)
        self.assertEqual(rows[0]["symbol"], "DSI20")
        self.assertTrue(any("product_type" not in r for r in seen))

    def test_the_real_errors_survive_when_every_shape_fails(self):
        def fake(req, url, timeout=25):
            raise RuntimeError("InputValidationFailed: Input validation failed: product_type")

        with mock.patch.object(cs, "api", fake):
            with self.assertRaises(RuntimeError) as e:
                sy.fetch(verbose=False)
        self.assertIn("product_type", str(e.exception))
        self.assertIn("What each one said", str(e.exception))

    def test_more_than_one_gateway_is_attempted(self):
        hosts = []

        def fake(req, url, timeout=25):
            hosts.append(url)
            raise RuntimeError("ServiceUnavailable: nope")

        with mock.patch.object(cs, "api", fake):
            with self.assertRaises(RuntimeError):
                sy.fetch(verbose=False)
        self.assertGreater(len({u.split("//")[-1].split("/")[0] for u in hosts}), 1)

    def test_a_listless_reply_is_called_a_shape_change(self):
        def fake(req, url, timeout=25):
            return {"msg_type": "active_symbols", "echo_req": {}}

        with mock.patch.object(cs, "api", fake):
            with self.assertRaises(RuntimeError) as e:
                sy.fetch(verbose=False)
        self.assertIn("response shape changed", str(e.exception))

    def test_an_alternative_list_key_is_accepted(self):
        def fake(req, url, timeout=25):
            return {"symbols": [{"underlying_symbol": "DSI10", "name": "Drift Switch 10"}]}

        with mock.patch.object(cs, "api", fake):
            rows = sy.fetch(verbose=False)
        self.assertEqual(rows[0]["underlying_symbol"], "DSI10")


class Gateways(unittest.TestCase):
    """One gateway answering is not the account's universe."""

    def _per_host(self):
        return {"api.derivws.com": [{"symbol": "R_100", "display_name": "Volatility 100 Index",
                                     "submarket_display_name": "Continuous Indices"}],
                "ws.derivws.com": [{"symbol": "R_100", "display_name": "Volatility 100 Index",
                                    "submarket_display_name": "Continuous Indices"},
                                   {"symbol": "DSI20", "display_name": "Drift Switch Index 20",
                                    "submarket_display_name": "Drift Switch Indices"}],
                "ws.binaryws.com": RuntimeError("ServiceUnavailable: nope")}

    def test_a_symbol_on_only_one_gateway_is_still_found(self):
        txt = sy.compare_gateways(self._per_host(), "drift|dsi")
        self.assertIn("DSI20", txt)
        self.assertIn("matched 1 symbol", txt)

    def test_absence_everywhere_is_stated_as_the_real_universe(self):
        txt = sy.compare_gateways(self._per_host(), "boom")
        self.assertIn("matched NOTHING on any gateway", txt)
        self.assertIn("real universe, not an endpoint quirk", txt)

    def test_a_failed_gateway_is_reported_not_hidden(self):
        txt = sy.compare_gateways(self._per_host())
        self.assertIn("ws.binaryws.com: failed", txt)
        self.assertIn("ServiceUnavailable", txt)

    def test_the_union_counts_each_symbol_once(self):
        txt = sy.compare_gateways(self._per_host())
        self.assertIn("union across gateways: 2 distinct symbols", txt)

    def test_submarkets_are_listed_so_a_family_can_be_spotted_by_eye(self):
        txt = sy.compare_gateways(self._per_host())
        self.assertIn("Drift Switch Indices (1)", txt)

    def test_fetch_all_keeps_going_after_a_gateway_fails(self):
        calls = []

        def fake(req, url, timeout=25):
            calls.append(url)
            if "binaryws" in url:
                raise RuntimeError("ServiceUnavailable: nope")
            return {"active_symbols": [{"symbol": "R_100", "display_name": "Volatility 100 Index"}]}

        with mock.patch.object(cs, "api", fake):
            got = sy.fetch_all(verbose=False)
        self.assertEqual(len(got), 3)
        self.assertIsInstance(got["ws.binaryws.com"], RuntimeError)
        self.assertIsInstance(got["api.derivws.com"], list)


class ClosedByCode(unittest.TestCase):
    """A family is closed only if its own code was measured, never because a sibling's name resembles it."""

    def _row(self, code, display):
        return {"symbol": code, "display": display, "market": "", "submarket": ""}

    def test_the_measured_step_index_is_closed(self):
        self.assertTrue(sy.is_closed(self._row("stpRNG", "Step Index")))

    def test_its_untested_siblings_are_not(self):
        for code, name in (("STPMUL", "Multi Step Index"), ("SKEWSTP1", "Skew Step Index 1"),
                           ("STPRNG2", "Step Index 200")):
            self.assertFalse(sy.is_closed(self._row(code, name)), name)

    def test_the_measured_volatility_and_spike_families_stay_closed(self):
        for code in ("R_100", "R_10", "1HZ250V", "BOOM500", "BOOM300N", "CRASH1000", "JD75"):
            self.assertTrue(sy.is_closed(self._row(code, "whatever")), code)

    def test_range_break_is_open(self):
        self.assertFalse(sy.is_closed(self._row("RB100", "Range Break 100")))

    def test_a_tag_always_wins_over_closure(self):
        r = self._row("R_100", "Skew Step Volatility 100 Index")
        self.assertIsNotNone(sy.tag(r))
        self.assertFalse(sy.is_closed(r))

    def test_a_forex_pair_is_not_closed_by_accident(self):
        self.assertFalse(sy.is_closed(self._row("frxXAUUSD", "Gold/USD")))


class GrepFields(unittest.TestCase):
    def test_the_submarket_is_searched(self):
        """Deriv's Step Index code is stpRNG and its display name may be the code; the only place the word
        "step" appears is the submarket, so a grep that skips it hides the whole family."""
        rows = [{"symbol": "stpRNG", "display": "stpRNG", "market": "synthetic_index",
                 "submarket": "step_index"}]
        hay = [f"{r['symbol']} {r['display']} {r['market']} {r['submarket']}" for r in rows]
        self.assertTrue(any(re.search("step", h, re.I) for h in hay))
        self.assertFalse(any(re.search("step", f"{r['symbol']} {r['display']}", re.I) for r in rows))


class TagBySubmarket(unittest.TestCase):
    """Deriv's brief response carries no display_name, so every display fell back to the code and the
    family tagger saw nothing: six untested symbols were reported as "0 worth auditing"."""

    def _row(self, code, sub):
        return {"symbol": code, "display": code, "market": "synthetic_index", "submarket": sub}

    def test_untested_step_siblings_are_tagged_without_a_display_name(self):
        for code in ("stpRNG2", "stpRNG3", "stpRNG4", "stpRNG5"):
            self.assertIsNotNone(sy.tag(self._row(code, "step_index")), code)
            self.assertFalse(sy.is_closed(self._row(code, "step_index")), code)

    def test_the_measured_step_index_stays_closed_and_untagged(self):
        r = self._row("stpRNG", "step_index")
        self.assertIsNone(sy.tag(r))
        self.assertTrue(sy.is_closed(r))

    def test_range_break_is_tagged_from_its_submarket(self):
        for code in ("RB100", "RB200"):
            self.assertIn("Range Break", sy.tag(self._row(code, "range_index")))

    def test_measured_families_are_not_tagged_by_submarket(self):
        for code, sub in (("R_100", "random_index"), ("BOOM500", "crash_index"), ("JD75", "jump_index")):
            self.assertIsNone(sy.tag(self._row(code, sub)), code)
            self.assertTrue(sy.is_closed(self._row(code, sub)), code)

    def test_display_name_tagging_still_works_where_a_name_exists(self):
        r = {"symbol": "X", "display": "Skew Step Index 90", "market": "Derived", "submarket": ""}
        self.assertIsNotNone(sy.tag(r))

    def test_the_full_record_is_requested_before_the_brief_one(self):
        seen = []

        def fake(req, url, timeout=25):
            seen.append(req.get("active_symbols"))
            return {"active_symbols": [{"symbol": "RB100", "display_name": "Range Break 100"}]}

        with mock.patch.object(cs, "api", fake):
            sy.fetch(verbose=False)
        self.assertEqual(seen[0], "full")
