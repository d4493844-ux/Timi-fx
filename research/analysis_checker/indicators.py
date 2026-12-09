"""Causal indicators: the value at bar i uses bars 0..i only."""
import numpy as np


def ema(x, n):
    x = np.asarray(x, float)
    a = 2.0 / (n + 1)
    out = np.empty_like(x)
    out[0] = x[0]
    for i in range(1, len(x)):
        out[i] = a * x[i] + (1 - a) * out[i - 1]
    return out


def rsi(c, n=14):
    c = np.asarray(c, float)
    out = np.full(len(c), np.nan)
    if len(c) <= n:
        return out
    d = np.diff(c)
    up, dn = np.maximum(d, 0.0), np.maximum(-d, 0.0)
    au, ad = up[:n].mean(), dn[:n].mean()
    out[n] = 100.0 if ad == 0 else 100.0 - 100.0 / (1.0 + au / ad)
    for i in range(n + 1, len(c)):
        au = (au * (n - 1) + up[i - 1]) / n
        ad = (ad * (n - 1) + dn[i - 1]) / n
        out[i] = 100.0 if ad == 0 else 100.0 - 100.0 / (1.0 + au / ad)
    return out


def atr(h, l, c, n=14):
    h, l, c = (np.asarray(v, float) for v in (h, l, c))
    out = np.full(len(c), np.nan)
    if len(c) <= n:
        return out
    tr = np.maximum(h[1:] - l[1:], np.maximum(np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])))
    a = tr[:n].mean()
    out[n] = a
    for i in range(n + 1, len(c)):
        a = (a * (n - 1) + tr[i - 1]) / n
        out[i] = a
    return out


def prior_max(x, n):
    """max of the previous n bars, excluding the current bar"""
    x = np.asarray(x, float)
    out = np.full(len(x), np.nan)
    if len(x) > n:
        out[n:] = np.lib.stride_tricks.sliding_window_view(x, n).max(axis=1)[:-1]
    return out


def prior_min(x, n):
    x = np.asarray(x, float)
    out = np.full(len(x), np.nan)
    if len(x) > n:
        out[n:] = np.lib.stride_tricks.sliding_window_view(x, n).min(axis=1)[:-1]
    return out
