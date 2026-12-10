#!/usr/bin/env python3
"""
Downloads years of daily bars from Yahoo and runs the walk-forward test on them, in one step.

  python3 research/analysis_checker/fetch_yahoo.py GC=F frxXAUUSD       # gold futures, spread assumed like spot gold
  python3 research/analysis_checker/fetch_yahoo.py EURUSD=X frxEURUSD
  python3 research/analysis_checker/fetch_yahoo.py GC=F frxXAUUSD --save-only

First argument is the Yahoo ticker, second is the symbol name used for the spread assumption. The CSV is saved in
research/analysis_checker/data/ (not committed to git). Installs yfinance for you if it is missing.
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
DATA_DIR = os.path.join(HERE, "data")


def to_ohlc_csv(df, path: str) -> int:
    """Writes Date,Open,High,Low,Close in that column order whatever shape the download came in."""
    df = df.copy()
    df.columns = [c[0] if isinstance(c, tuple) else c for c in df.columns]      # newer yfinance returns two-level columns
    df = df[["Open", "High", "Low", "Close"]].dropna()
    df.index.name = "Date"
    df.to_csv(path)
    return len(df)


def main(argv=None) -> None:
    a = list(sys.argv[1:] if argv is None else argv)
    save_only = "--save-only" in a
    a = [x for x in a if x != "--save-only"]
    if len(a) != 2:
        sys.exit(__doc__)
    ticker, name = a
    try:
        import yfinance as yf
    except ImportError:
        print("Installing yfinance ...", flush=True)
        subprocess.check_call([sys.executable, "-m", "pip", "install", "--user", "-q", "yfinance"])
        import yfinance as yf
    df = yf.download(ticker, start="2000-01-01", auto_adjust=False, progress=False)
    if df is None or len(df) == 0:
        sys.exit(f"Yahoo returned nothing for {ticker}.")
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, f"{name}_yahoo_daily.csv")
    n = to_ohlc_csv(df, path)
    print(f"{n} daily bars of {ticker} saved to {path}", flush=True)
    if not save_only:
        from analysis_checker import walk_forward
        walk_forward.main(["--csv", path, "--name", name, "--gran", "86400"])


if __name__ == "__main__":
    main()
