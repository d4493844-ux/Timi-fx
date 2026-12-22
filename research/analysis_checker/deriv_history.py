"""
Candle history from Deriv's public websocket (the same endpoint and app id the repo's
ml/scripts/collect_data.py uses). Needs the `websockets` package. Candles are cached on disk.
"""
import asyncio
import json
import os
import time
from typing import Awaitable, Callable, Dict, List, Optional

import numpy as np

from .candles import TF_SECONDS, clean, load_ohlc_csv, save_ohlc_csv

URLS = [
    "wss://api.derivws.com/trading/v1/options/ws/public",   # current public endpoint, no login
    "wss://ws.derivws.com/websockets/v3?app_id=1089",       # older endpoint
    "wss://ws.binaryws.com/websockets/v3?app_id=1089",
]
URL = URLS[0]
PAGE = 5000
CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
MAX_AGE = {"15M": 600, "1H": 1800, "4H": 3600, "1D": 6 * 3600}   # seconds before the cache is refreshed


def deriv_symbol(pair: str) -> str:
    return "frx" + pair


def request(symbol: str, granularity: int, end, count: int = PAGE) -> dict:
    return {"ticks_history": symbol, "adjust_start_time": 1, "count": count, "end": end,
            "granularity": granularity, "style": "candles"}


PAGE_DELAY = 0.4          # seconds between history requests, Deriv rate limits the expensive ones
RATE_WAIT = 30            # seconds to wait when the limit is hit
RATE_RETRIES = 8
PROGRESS_NOTE: Optional[Callable[[str], None]] = None
PROGRESS: Optional[Callable[[int, int], None]] = None    # called with (candles so far, pages done)


async def collect(fetch_page: Callable[[object], Awaitable[List[dict]]], pages: int,
                  count: int = PAGE) -> List[dict]:
    """Walk backwards in time one page at a time. fetch_page(end) returns candle dicts,
    oldest first. Stops early when a page comes back short or empty."""
    out: Dict[int, dict] = {}
    end: object = "latest"
    prev_earliest = None
    for page_no in range(pages):
        candles = await fetch_page(end)
        if not candles:
            break
        for c in candles:
            out[int(c["epoch"])] = c
        if PROGRESS:
            PROGRESS(len(out), page_no + 1)
        earliest = int(candles[0]["epoch"])
        if prev_earliest is not None and earliest >= prev_earliest:
            break          # no older data came back
        prev_earliest = earliest
        end = earliest - 1
    return [out[k] for k in sorted(out)]


def to_arrays(candles: List[dict]) -> Dict[str, np.ndarray]:
    d = {k: np.array([float(c[k]) for c in candles]) for k in ("open", "high", "low", "close")}
    d["epoch"] = np.array([float(c["epoch"]) for c in candles])
    return clean(d)


async def _fetch_one(url: str, symbol: str, granularity: int, pages: int) -> List[dict]:
    import websockets  # imported late so the rest of the package works without it
    async with websockets.connect(url, ping_interval=None, open_timeout=20) as ws:
        async def fetch_page(end):
            tries = 0
            while True:
                await asyncio.sleep(PAGE_DELAY)
                await ws.send(json.dumps(request(symbol, granularity, end)))
                while True:
                    msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=25))
                    if "error" in msg or "candles" in msg:
                        break
                if "candles" in msg:
                    return msg["candles"]
                text = msg["error"].get("message", "Deriv error")
                if "rate limit" in text.lower() and tries < RATE_RETRIES:
                    tries += 1
                    if PROGRESS_NOTE:
                        PROGRESS_NOTE(f"rate limit hit, waiting {RATE_WAIT}s (retry {tries}/{RATE_RETRIES})")
                    await asyncio.sleep(RATE_WAIT)
                    continue
                raise RuntimeError(text)
        return await collect(fetch_page, pages)


async def _fetch_async(symbol: str, granularity: int, pages: int) -> List[dict]:
    urls = [os.environ["TIMI_DERIV_URL"]] if os.environ.get("TIMI_DERIV_URL") else URLS
    errors = []
    for url in urls:
        try:
            return await _fetch_one(url, symbol, granularity, pages)
        except Exception as e:
            errors.append(f"{url.split('/')[2]}: {e}")
    raise RuntimeError("; ".join(errors))


def fetch_history(pair: str, tf: str, pages: int = 6) -> Dict[str, np.ndarray]:
    candles = asyncio.run(_fetch_async(deriv_symbol(pair), TF_SECONDS[tf], pages))
    if len(candles) < 200:
        raise RuntimeError(f"Deriv returned only {len(candles)} candles for {pair} {tf}")
    return to_arrays(candles)


def ensure_candles(pair: str, tf: str, pages: int = 6, cache_dir: str = CACHE_DIR,
                   fetcher: Optional[Callable] = None, now: Optional[float] = None):
    """Returns (arrays, note). Uses the cache while it is fresh, refreshes otherwise, and falls back
    to a stale cache with a note if the download fails."""
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, f"{deriv_symbol(pair)}_{tf}.csv")
    now = time.time() if now is None else now
    fetcher = fetcher or fetch_history
    have = os.path.exists(path)
    if have and now - os.path.getmtime(path) < MAX_AGE[tf]:
        return load_ohlc_csv(path), ""
    try:
        d = fetcher(pair, tf, pages)
        save_ohlc_csv(path, d)
        return d, ""
    except Exception as e:
        if have:
            return load_ohlc_csv(path), f"Could not refresh candles ({e}); used the saved copy."
        raise
