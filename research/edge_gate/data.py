"""Load 1-minute prices and turn them into 5-minute bars (UTC).

Sources used in this build (free and public):
  - Oanda 1-minute candles mirrored in the GitHub repo FutureSharks/financial-data:
    XAU_USD 2006-03 to 2020-05, NAS100_USD 2005-01 to 2020-05, EUR_JPY and EUR_USD
    (USDJPY is built as EURJPY / EURUSD, minute by minute).
  - Gold 1-minute 2020 to 2025 from the GitHub repo parshant65-lang/Gold-XAUUSD-1m-2020-2025-Historical-Data.
  - Deriv's own MT5 history, if you export it (see load_mt5_csv), is better than both. Use it when you can.
"""
import glob
import os

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "data")
SRC = os.path.join(HERE, "data_src")   # get_data.sh clones the public sources here
OANDA_ROOT = os.environ.get(
    "OANDA_ROOT", os.path.join(SRC, "financial-data/pyfinancialdata/data/currencies/oanda"))
QQQ_ROOT = os.environ.get(
    "QQQ_ROOT", os.path.join(SRC, "qqq_etf_predictor/Project/QQQ_historico_5m"))
GOLD2020_ROOT = os.environ.get(
    "GOLD2020_ROOT", os.path.join(SRC, "Gold-XAUUSD-1m-2020-2025-Historical-Data/XAUUSD/1m"))


def _resample5(df):
    """1-minute OHLCV (UTC index) -> 5-minute OHLCV, bars labelled by their start."""
    o = df["open"].resample("5min").first()
    h = df["high"].resample("5min").max()
    l = df["low"].resample("5min").min()
    c = df["close"].resample("5min").last()
    v = df["volume"].resample("5min").sum()
    out = pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": v}).dropna()
    return out


def _read_oanda_1m(name):
    files = sorted(glob.glob(os.path.join(OANDA_ROOT, name, "*", "*.csv")))
    if not files:
        raise FileNotFoundError(f"no Oanda files for {name} under {OANDA_ROOT}")
    parts = []
    for f in files:
        d = pd.read_csv(f, parse_dates=["time"])
        parts.append(d)
    d = pd.concat(parts).drop_duplicates("time").set_index("time").sort_index()
    d.index = d.index.tz_localize("UTC")
    return d[["open", "high", "low", "close", "volume"]].astype(float)


def _cache_path(sym):
    return os.path.join(CACHE, f"{sym}_5m.parquet")


def build_cache():
    os.makedirs(CACHE, exist_ok=True)
    xau = _read_oanda_1m("XAU_USD")
    _resample5(xau).to_parquet(_cache_path("XAUUSD"))
    del xau
    nas = _read_oanda_1m("NAS100_USD")
    _resample5(nas).to_parquet(_cache_path("US100"))
    del nas
    ej = _read_oanda_1m("EUR_JPY")
    eu = _read_oanda_1m("EUR_USD")
    idx = ej.index.intersection(eu.index)
    ej, eu = ej.loc[idx], eu.loc[idx]
    uj = pd.DataFrame({
        "open": ej["open"] / eu["open"],
        "close": ej["close"] / eu["close"],
        # cross high/low are not exact; bound them by the cross of the extremes
        "high": np.maximum(ej["high"] / eu["low"], 0) ,
        "low": ej["low"] / eu["high"],
        "volume": ej["volume"] + eu["volume"],
    }, index=idx)
    # keep high/low inside a sane band around open/close (the extreme cross overstates range)
    oc_hi = uj[["open", "close"]].max(axis=1)
    oc_lo = uj[["open", "close"]].min(axis=1)
    uj["high"] = np.minimum(uj["high"], oc_hi + (uj["high"] - oc_hi) * 0.5)
    uj["low"] = np.maximum(uj["low"], oc_lo - (oc_lo - uj["low"]) * 0.5)
    _resample5(uj).to_parquet(_cache_path("USDJPY"))
    build_recent()


def build_recent():
    """Second-source data for the recent check (gate 3)."""
    os.makedirs(CACHE, exist_ok=True)
    g = load_gold2020_1m()
    if g is not None:
        _resample5(g).to_parquet(_cache_path("XAUUSD_2020"))
    q = load_qqq_5m()
    if q is not None:
        q.to_parquet(_cache_path("US100_2020"))


def load_qqq_5m():
    """QQQ (the Nasdaq-100 ETF) 5-minute bars 2020-01 to 2025-08 from the GitHub repo
    Hugo966/qqq_etf_predictor. Stamps are New York time. Used as a stand-in for US Tech 100
    in the cash session only (09:30-16:00)."""
    files = sorted(glob.glob(os.path.join(QQQ_ROOT, "QQQ_5min_data_20*.csv")))
    if not files:
        return None
    d = pd.concat(pd.read_csv(f, usecols=["timestamp", "open", "high", "low", "close", "volume"]) for f in files)
    t = pd.to_datetime(d["timestamp"]).dt.tz_localize("America/New_York", ambiguous="NaT", nonexistent="NaT")
    d = d.set_index(t.dt.tz_convert("UTC"))
    d = d[d.index.notna()]
    d = d[~d.index.duplicated()].sort_index()
    return d[["open", "high", "low", "close", "volume"]].astype(float)


def load_gold2020_1m():
    files = sorted(glob.glob(os.path.join(GOLD2020_ROOT, "*", "*", "*.csv")))
    if not files:
        return None
    d = pd.concat(pd.read_csv(f) for f in files if os.path.getsize(f) > 100)
    d["time"] = pd.to_datetime(d["timestamp"], unit="ms", utc=True)
    d = d.drop_duplicates("time").set_index("time").sort_index()
    return d[["open", "high", "low", "close", "volume"]].astype(float)


def load_mt5_csv(path):
    """Deriv MT5 export (History Center -> Export bars). Columns: <DATE> <TIME> <OPEN> <HIGH> <LOW> <CLOSE> <TICKVOL> ...
    Deriv server time is GMT/UTC. Returns 5-minute bars."""
    d = pd.read_csv(path, sep=None, engine="python")
    d.columns = [c.strip("<>").lower() for c in d.columns]
    raw = d["date"].astype(str) + " " + (d["time"].astype(str) if "time" in d else "00:00:00")
    try:
        t = pd.to_datetime(raw, format="%Y.%m.%d %H:%M:%S", utc=True)
    except ValueError:
        t = pd.to_datetime(raw, utc=True)
    out = pd.DataFrame({"open": d["open"], "high": d["high"], "low": d["low"], "close": d["close"],
                        "volume": d.get("tickvol", d.get("vol", 0))}).set_index(t).astype(float)
    return _resample5(out) if (out.index[1] - out.index[0]) < pd.Timedelta("5min") else out


def cache_from_mt5(sym, path):
    """Replace the cache for sym (XAUUSD, US100, USDJPY) with your own Deriv MT5 export."""
    os.makedirs(CACHE, exist_ok=True)
    load_mt5_csv(path).to_parquet(_cache_path(sym))


def load(sym):
    """sym in XAUUSD, US100, USDJPY, XAUUSD_2020. Index is UTC."""
    p = _cache_path(sym)
    if not os.path.exists(p):
        raise FileNotFoundError(f"{p} missing: run `python3 run_all.py --build-cache` first")
    return pd.read_parquet(p)
