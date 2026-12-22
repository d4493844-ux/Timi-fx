#!/usr/bin/env python3
"""
Check one analysis from the command line.

  python3 research/analysis_checker/check.py my_analysis.txt                    # downloads candles from Deriv
  python3 research/analysis_checker/check.py my_analysis.txt --data ml/data/frxEURUSD.csv   # local 1 minute file

my_analysis.txt is the filled template from TEMPLATE.md.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import candles, deriv_history, engine, parser, report  # noqa: E402


def check_text(text: str, data_path: str = None, pages: int = 6) -> str:
    s = parser.parse_template(text)
    if s.errors:
        return report.format_errors(s)
    note = ""
    if data_path:
        d = candles.resample(candles.load_ohlc_csv(data_path), candles.TF_SECONDS[s.tf])
    else:
        d, note = deriv_history.ensure_candles(s.pair, s.tf, pages)
    out = report.format_result(s, engine.run_check(s, d))
    return out + (f"\n\nNote: {note}" if note else "")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--data", help="local candle CSV (epoch,open,high,low,close), any finer timeframe")
    ap.add_argument("--pages", type=int, default=6, help="pages of 5000 candles to download")
    a = ap.parse_args()
    with open(a.file) as f:
        print(check_text(f.read(), a.data, a.pages))


if __name__ == "__main__":
    main()
