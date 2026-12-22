"""
Causal position functions for the null engine.

Each function takes a list of closes and returns a list of positions
(-1, 0, 1) of the same length. The position at bar i may use bars 0..i only.
core.check_causal enforces this. Note: whole-series percentiles (like the vol
filters in research/genome_clean.py) are NOT causal and are rejected.
"""
import math
from typing import Dict, List


def momentum(closes: List[float], lb: int) -> List[int]:
    pos = [0] * len(closes)
    for i in range(lb, len(closes)):
        pos[i] = 1 if closes[i] > closes[i - lb] else -1 if closes[i] < closes[i - lb] else 0
    return pos


def _ema(p: List[float], n: int) -> List[float]:
    k = 2 / (n + 1)
    e, out = p[0], [p[0]]
    for x in p[1:]:
        e = x * k + e * (1 - k)
        out.append(e)
    return out


def ema_cross(closes: List[float], fast: int, slow: int) -> List[int]:
    pos = [0] * len(closes)
    if len(closes) <= slow:
        return pos
    ef, es = _ema(closes, fast), _ema(closes, slow)
    for i in range(slow, len(closes)):
        pos[i] = 1 if ef[i] > es[i] else -1
    return pos


def donchian(closes: List[float], n: int) -> List[int]:
    pos, cur, half = [0] * len(closes), 0, max(1, n // 2)
    for i in range(n, len(closes)):
        up, dn = max(closes[i - n:i]), min(closes[i - n:i])
        eu, ed = max(closes[i - half:i]), min(closes[i - half:i])
        if cur == 0:
            cur = 1 if closes[i] > up else -1 if closes[i] < dn else 0
        elif cur == 1 and closes[i] < ed:
            cur = 0
        elif cur == -1 and closes[i] > eu:
            cur = 0
        pos[i] = cur
    return pos


def rsi_reversion(closes: List[float], n: int, lo: float, hi: float) -> List[int]:
    pos = [0] * len(closes)
    for i in range(n, len(closes)):
        g = l = 0.0
        for k in range(i - n + 1, i + 1):
            d = closes[k] - closes[k - 1]
            if d > 0:
                g += d
            else:
                l -= d
        rsi = 100 - 100 / (1 + g / (l or 1e-12))
        pos[i] = 1 if rsi < lo else -1 if rsi > hi else pos[i - 1]
    return pos


def zscore_reversion(closes: List[float], n: int, z: float) -> List[int]:
    pos = [0] * len(closes)
    for i in range(n, len(closes)):
        w = closes[i - n:i]
        m = sum(w) / n
        s = math.sqrt(sum((x - m) ** 2 for x in w) / n)
        if s > 0:
            zz = (closes[i] - m) / s
            pos[i] = -1 if zz > z else 1 if zz < -z else (0 if abs(zz) < 0.2 else pos[i - 1])
    return pos


REGISTRY: Dict[str, callable] = {
    "momentum": momentum,
    "ema_cross": ema_cross,
    "donchian": donchian,
    "rsi_reversion": rsi_reversion,
    "zscore_reversion": zscore_reversion,
}
