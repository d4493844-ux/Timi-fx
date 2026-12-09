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

URL = "wss://ws.derivws.com/websockets/v3?app_id=1089"
PAGE = 5000
CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
MAX_AGE = {"15M": 600, "1H": 1800, "4H": 3600, "1D": 6 * 3600}   # seconds before the cache is refreshed


def deriv_symbol(pair: str) -> str:
    return "frx" + pair


def request(symbol: str, granularity: int, end, count: int = PAGE) -> dict:
    return {"ticks_history": symbol, "adjust_start_time": 1, "count": count, "end": end,
            "granularity": granularity, "style": "candles"}


async def collect(fetch_page: Callable[[object], Awaitable[List[dict]]], pages: int,
                  count: int = PAGE) -> List[dict]:
    """Walk backwards in time one page at a time. fetch_page(end) returns candle dicts,
    oldest first. Stops early when a page comes back short or empty."""
    out: Dict[int, dict] = {}
    end: object = "latest"
    for _ in range(pages):
        candles = await fetch_page(end)
        if not candles:
            break
        for c in candles:
            out[int(c["epoch"])] = c
        earliest = int(candles[0]["epoch"])
        if len(candles) < count - 5:
            break
        end = earliest - 1
    return [out[k] for k in sorted(out)]


def to_arrays(candles: List[dict]) -> Dict[str, np.ndarray]:
    d = {k: np.array([float(c[k]) for c in candles]) for k in ("open", "high", "low", "close")}
    d["epoch"] = np.array([float(c["epoch"]) for c in candles])
    return clean(d)


async def _fetch_async(symbol: str, granularity: int, pages: int) -> List[dict]:
    import websockets  # imported late so the rest of the package works without it
    async with websockets.connect(URL, ping_interval=None) as ws:
        async def fetch_page(end):
            await ws.send(json.dumps(request(symbol, granularity, end)))
            while True:
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=25))
                if "error" in msg:
                    raise RuntimeError(msg["error"].get("message", "Deriv error"))
                if "candles" in msg:
                    return msg["candles"]
        return await collect(fetch_page, pages)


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
