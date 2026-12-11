import os
import sys
import tempfile
import unittest

os.environ["TIMI_TRIAL_LOG"] = "off"    # tests must not write to the real trial ledger

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import spec_scrape as ss, swap_audit as sa  # noqa: E402

PAGE = """
<html><body>
<table>
<thead><tr><th>Instrument</th><th>Contract size</th><th>Base currency</th><th>Min size</th>
<th>Min spread</th><th>Margin required (%)</th><th>Swap long (pts)</th><th>Swap short (pts)</th>
<th>Trading hours (gmt)</th></tr></thead>
<tbody>
<tr><td><span>AUDJPY</span></td><td>100,000</td><td>AUD</td><td>0.01</td><td>0.016</td><td>0.10%</td>
    <td>7.61</td><td>-14.09</td><td>Sun 22:10 - Fri 21:55</td></tr>
<tr><td>AUDUSD</td><td>100,000</td><td>AUD</td><td>0.01</td><td>0.00007</td><td>0.10%</td>
    <td>-1.22</td><td>-4.30</td><td>Sun 22:10</td></tr>
<tr><td>EURJPY micro</td><td>1,000</td><td>EUR</td><td>0.1</td><td>0.015</td><td>0.10%</td>
    <td>2.40</td><td>-8.80</td><td>Sun 22:05</td></tr>
</tbody></table>
<p>Showing 1- 3 of 70</p>
</body></html>
"""

# Same data, different column order and wording, as Deriv's regional sites differ
REORDERED = """
<table><tr><th>Symbol</th><th>Swap short (points)</th><th>Swap long (points)</th><th>Contract Size</th></tr>
<tr><td>GBPJPY</td><td>-15.00</td><td>9.00</td><td>100000</td></tr></table>
"""


class ParseHtml(unittest.TestCase):
    def test_finds_the_header_and_only_the_data_rows(self):
        hdr, body = ss.parse_spec_html(PAGE)
        self.assertIn("Swap long (pts)", hdr)
        self.assertEqual(len(body), 3)
        self.assertEqual(body[0][0], "AUDJPY")

    def test_maps_columns_by_name_and_strips_formatting(self):
        t = ss.to_swap_table(*ss.parse_spec_html(PAGE))
        self.assertEqual(t["AUDJPY"][:2], (7.61, -14.09))
        self.assertEqual(t["AUDJPY"][2], 100000.0)          # comma stripped
        self.assertEqual(t["AUDUSD"][:2], (-1.22, -4.30))
        self.assertEqual(t["EURJPYMICRO"][2], 1000.0)       # whitespace removed from the name

    def test_column_order_does_not_matter(self):
        t = ss.to_swap_table(*ss.parse_spec_html(REORDERED))
        self.assertEqual(t["GBPJPY"][:2], (9.00, -15.00))   # long and short not swapped by position

    def test_a_table_without_swap_columns_is_refused_clearly(self):
        hdr, body = ss.parse_spec_html("<table><tr><th>A</th><th>B</th><th>C</th></tr>"
                                       "<tr><td>EURUSD</td><td>1</td><td>2</td></tr></table>")
        with self.assertRaises(ValueError) as c:
            ss.to_swap_table(hdr, body)
        self.assertIn("no swap long/short", str(c.exception))

    def test_an_empty_page_returns_nothing_rather_than_raising(self):
        self.assertEqual(ss.parse_spec_html("<html><body>nothing</body></html>"), ([], []))

    def test_several_pages_concatenated_are_all_collected(self):
        combined = PAGE + "\n<!-- page break -->\n" + REORDERED
        hdr, body = ss.parse_spec_html(combined)
        t = ss.to_swap_table(hdr, body)
        self.assertIn("AUDJPY", t)
        self.assertEqual(len(body), 4)


class CsvRoundTrip(unittest.TestCase):
    def test_the_csv_feeds_the_audit_unchanged(self):
        t = ss.to_swap_table(*ss.parse_spec_html(PAGE))
        p = ss.write_csv(t, os.path.join(tempfile.mkdtemp(), "s.csv"))
        back = sa.parse_table(p)
        self.assertEqual(set(back), set(t))
        self.assertEqual(back["AUDJPY"][:2], (7.61, -14.09))
        rows = sa.audit(back)
        by = {r["symbol"]: r for r in rows}
        self.assertEqual(by["AUDJPY"]["verdict"], "VIABLE")
        self.assertEqual(by["AUDUSD"]["verdict"], "UNVIABLE")

    def test_the_parsed_numbers_match_the_verified_seed(self):
        """The scrape must reproduce what was read off the page by hand, or it is not trustworthy."""
        t = ss.to_swap_table(*ss.parse_spec_html(PAGE))
        for sym in ("AUDJPY", "AUDUSD"):
            self.assertEqual(t[sym][:2], sa.SEED[sym][:2])


if __name__ == "__main__":
    unittest.main()
