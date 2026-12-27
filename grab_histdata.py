#!/usr/bin/env python3
"""Fetch HistData 1-minute zips for the long-feed test. Skips anything already downloaded."""
import os
import sys
from histdata import download_hist_data as dl
from histdata.api import Platform as P, TimeFrame as TF

OUT = "research/analysis_checker/data/histdata"
FIRST = int(sys.argv[1]) if len(sys.argv) > 1 else 2014
THIS_YEAR = 2026
PAIRS = ("usdjpy", "xauusd")

os.makedirs(OUT, exist_ok=True)
have = {f.lower() for f in os.listdir(OUT)}
got = skipped = failed = 0

for pair in PAIRS:
    for year in range(FIRST, THIS_YEAR):
        if any(pair in h and str(year) in h for h in have):
            print(f"  have   {pair} {year}")
            skipped += 1
            continue
        try:
            dl(year=str(year), pair=pair, platform=P.GENERIC_ASCII,
               time_frame=TF.ONE_MINUTE, output_directory=OUT, verbose=False)
            print(f"  got    {pair} {year}")
            got += 1
        except Exception as e:
            print(f"  FAILED {pair} {year}: {str(e)[:80]}")
            failed += 1
    for m in range(1, 13):          # the current year is served month by month
        tag = f"{THIS_YEAR}{m:02d}"
        if any(pair in h and tag in h for h in have):
            skipped += 1
            continue
        try:
            dl(year=str(THIS_YEAR), month=str(m), pair=pair, platform=P.GENERIC_ASCII,
               time_frame=TF.ONE_MINUTE, output_directory=OUT, verbose=False)
            print(f"  got    {pair} {THIS_YEAR}-{m:02d}")
            got += 1
        except Exception as e:
            print(f"  (none) {pair} {THIS_YEAR}-{m:02d}: {str(e)[:60]}")
            failed += 1

print(f"\ndownloaded {got}, already had {skipped}, failed or not published yet {failed}")
print(f"files now in {OUT}: {len(os.listdir(OUT))}")
print("\nNext: python3 research/analysis_checker/long_feed.py --inventory")
