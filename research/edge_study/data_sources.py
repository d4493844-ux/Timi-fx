"""
Market data download and parsing for the edge study. Standard library only.

  Crypto and gold proxy: Binance public market data (data-api.binance.vision),
                         daily bars since listing and hourly bars for 2 years.
                         PAXGUSDT (gold-backed token) stands in for gold.
  FX majors and crosses: ECB euro reference rates (one fixing per day, 1999 on),
                         converted into pairs. These are fixings, not tradable
                         quotes, so FX daily results are indicative only.

Files are written as CSV with columns ts,close.
"""
import csv
import hashlib
import io
import json
import os
import time
import urllib.request
import zipfile
from typing import Dict, List, Tuple

BINANCE = "https://data-api.binance.vision/api/v3/klines"
ECB_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip"
UA = {"User-Agent": "Mozilla/5.0 (timi-edge-study)"}

# quote = units of column X per 1 EUR in the ECB file
ECB_PAIRS = {
    "EURUSD": ("USD", None, False),
    "GBPUSD": ("USD", "GBP", False),
    "USDJPY": ("JPY", "USD", False),
    "AUDUSD": ("USD", "AUD", False),
    "USDCAD": ("CAD", "USD", False),
    "USDCHF": ("CHF", "USD", False),
    "NZDUSD": ("USD", "NZD", False),
    "EURGBP": ("GBP", None, False),
    "EURJPY": ("JPY", None, False),
    "GBPJPY": ("JPY", "GBP", False),
    "AUDJPY": ("JPY", "AUD", False),
}


def http_get(url: str, tries: int = 4, timeout: int = 40) -> bytes:
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return r.read()
        except Exception:
            if k == tries - 1:
                raise
            time.sleep(1.5 * (k + 1))
    return b""


# ---------------------------------------------------------------- Binance
def parse_klines(rows: list, now_ms: int = None) -> List[Tuple[int, float]]:
    """rows are Binance kline arrays. Candles that have not closed yet are dropped."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    out = []
    for r in rows:
        open_time, close, close_time = int(r[0]), float(r[4]), int(r[6])
        if close_time <= now_ms and close > 0:
            out.append((open_time, close))
    return out


def fetch_binance(symbol: str, interval: str, start_ms: int) -> List[Tuple[int, float]]:
    out: Dict[int, float] = {}
    cursor = start_ms
    while True:
        url = f"{BINANCE}?symbol={symbol}&interval={interval}&startTime={cursor}&limit=1000"
        rows = json.loads(http_get(url))
        if not rows:
            break
        for ts, c in parse_klines(rows):
            out[ts] = c
        if len(rows) < 1000:
            break
        cursor = int(rows[-1][0]) + 1
        time.sleep(0.15)
    return sorted(out.items())


# -------------------------------------------------------------------- ECB
def parse_ecb_csv(text: str) -> Dict[str, Dict[str, float]]:
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    header = [h.strip() for h in rows[0]]
    data: Dict[str, Dict[str, float]] = {}
    for row in rows[1:]:
        if not row or not row[0].strip():
            continue
        rec = {}
        for k, ccy in enumerate(header[1:], start=1):
            if ccy and k < len(row):
                v = row[k].strip()
                if v and v != "N/A":
                    try:
                        rec[ccy] = float(v)
                    except ValueError:
                        pass
        data[row[0].strip()] = rec
    return data


def ecb_pair_series(data: Dict[str, Dict[str, float]], pair: str) -> List[Tuple[str, float]]:
    num, den, _ = ECB_PAIRS[pair]
    out = []
    for d in sorted(data):
        rec = data[d]
        if num not in rec or (den is not None and den not in rec):
            continue
        v = rec[num] / rec[den] if den else rec[num]
        if v > 0:
            out.append((d, v))
    return out


def fetch_ecb() -> Dict[str, Dict[str, float]]:
    z = zipfile.ZipFile(io.BytesIO(http_get(ECB_URL, timeout=90)))
    return parse_ecb_csv(z.read(z.namelist()[0]).decode("utf-8", "replace"))


# -------------------------------------------------------------------- IO
def save_series(path: str, rows) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ts", "close"])
        w.writerows(rows)


def load_series(path: str):
    ts, closes = [], []
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            try:
                c = float(r["close"])
            except (ValueError, KeyError):
                continue
            if c > 0:
                ts.append(r["ts"])
                closes.append(c)
    return ts, closes


def file_fingerprint(path: str) -> Dict:
    h = hashlib.sha256()
    n = 0
    first = last = None
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            n += 1
            first = first or r["ts"]
            last = r["ts"]
    return {"rows": n, "first": first, "last": last, "sha256": h.hexdigest()[:12]}
