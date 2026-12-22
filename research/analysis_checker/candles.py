"""Candle loading, saving and resampling. Arrays are numpy, epoch is UTC seconds."""
import csv
from typing import Dict

import numpy as np

TF_SECONDS = {"15M": 900, "1H": 3600, "4H": 14400, "1D": 86400}
_ALIASES = {"epoch": "epoch", "time": "epoch", "ts": "epoch", "timestamp": "epoch",
            "open": "open", "high": "high", "low": "low", "close": "close"}


def load_ohlc_csv(path: str) -> Dict[str, np.ndarray]:
    cols = {k: [] for k in ("epoch", "open", "high", "low", "close")}
    with open(path, newline="") as f:
        rd = csv.DictReader(f)
        names = {_ALIASES[n.strip().lower()]: n for n in rd.fieldnames or [] if n.strip().lower() in _ALIASES}
        missing = [k for k in cols if k not in names]
        if missing:
            raise ValueError(f"{path} is missing columns: {missing}")
        for r in rd:
            try:
                vals = {k: float(r[names[k]]) for k in cols}
            except (ValueError, TypeError):
                continue
            if vals["close"] > 0 and vals["high"] >= vals["low"]:
                for k in cols:
                    cols[k].append(vals[k])
    return clean({k: np.array(v) for k, v in cols.items()})


def clean(d: Dict[str, np.ndarray]) -> Dict[str, np.ndarray]:
    order = np.argsort(d["epoch"], kind="stable")
    d = {k: v[order] for k, v in d.items()}
    keep = np.concatenate([[True], np.diff(d["epoch"]) > 0])
    return {k: v[keep] for k, v in d.items()}


def save_ohlc_csv(path: str, d: Dict[str, np.ndarray]) -> None:
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["epoch", "open", "high", "low", "close"])
        for i in range(len(d["epoch"])):
            w.writerow([int(d["epoch"][i]), d["open"][i], d["high"][i], d["low"][i], d["close"][i]])


def granularity(d) -> int:
    return int(np.median(np.diff(d["epoch"]))) if len(d["epoch"]) > 2 else 0


def resample(d: Dict[str, np.ndarray], tf_seconds: int) -> Dict[str, np.ndarray]:
    """Aggregate finer candles into tf_seconds candles. The last bucket is dropped
    because it may be incomplete."""
    g = granularity(d)
    if g == tf_seconds:
        return d
    if g > tf_seconds:
        raise ValueError(f"data is {g}s candles, cannot build {tf_seconds}s candles from it")
    b = (d["epoch"] // tf_seconds).astype(np.int64)
    starts = np.flatnonzero(np.concatenate([[True], b[1:] != b[:-1]]))
    out = {
        "epoch": (b[starts] * tf_seconds).astype(float),
        "open": d["open"][starts],
        "high": np.maximum.reduceat(d["high"], starts),
        "low": np.minimum.reduceat(d["low"], starts),
        "close": d["close"][np.concatenate([starts[1:] - 1, [len(b) - 1]])],
    }
    return {k: v[:-1] for k, v in out.items()}
