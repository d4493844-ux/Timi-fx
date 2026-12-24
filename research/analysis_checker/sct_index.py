"""
Stochastic Counterwalk Theory: the Randomness Deviation Index.

Four standard tests on a window of returns, each turned into a bell-curve score and combined by
Stouffer's method:

  D  drift        sum(r) / sqrt(sum(r^2))                     ~ N(0,1) on a fair walk
  A  memory       Lo-MacKinlay robust variance ratio z*(q)      ~ N(0,1) on a fair walk
  V  swings       Engle ARCH-LM, n R^2 on p lags                ~ chi2(p) on a pure walk
  H  entropy      Bandt-Pompe order-3 patterns, G = 2N(ln6-H)   ~ chi2(5) on a pure walk

  R_dir   = (zD + zA) / sqrt(2)   tests the fair walk: the only reading that can justify buy or sell
  R_shape = (zV + zH) / sqrt(2)   tests the pure walk beyond direction: swing bunching, pattern bias

numpy and the standard library only. See the Stochastic Counterwalk Theory doc for the proofs.
"""
import math
from typing import Dict

import numpy as np


# ---------- distribution helpers (no scipy) ----------
def norm_sf(z: float) -> float:
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def norm_isf(p: float) -> float:
    """z with P(Z > z) = p. Acklam's rational approximation, refined by one Newton step."""
    p = min(max(p, 1e-300), 1 - 1e-16)
    q = 1.0 - p
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
         1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00, 3.754408661907416e+00]
    lo, hi = 0.02425, 1 - 0.02425
    if q < lo:
        t = math.sqrt(-2 * math.log(q))
        x = (((((c[0]*t+c[1])*t+c[2])*t+c[3])*t+c[4])*t+c[5]) / ((((d[0]*t+d[1])*t+d[2])*t+d[3])*t+1)
    elif q <= hi:
        t = q - 0.5
        s = t * t
        x = (((((a[0]*s+a[1])*s+a[2])*s+a[3])*s+a[4])*s+a[5])*t / (((((b[0]*s+b[1])*s+b[2])*s+b[3])*s+b[4])*s+1)
    else:
        t = math.sqrt(-2 * math.log(p))
        x = -(((((c[0]*t+c[1])*t+c[2])*t+c[3])*t+c[4])*t+c[5]) / ((((d[0]*t+d[1])*t+d[2])*t+d[3])*t+1)
    # Newton refinement on the upper tail
    e = norm_sf(x) - p
    x = x + e * math.sqrt(2 * math.pi) * math.exp(x * x / 2)
    return x


def chi2_sf(x: float, k: int) -> float:
    """Upper tail of chi-square with k degrees of freedom (regularized incomplete gamma Q)."""
    if x <= 0:
        return 1.0
    a, x = k / 2.0, x / 2.0
    gln = math.lgamma(a)
    if x < a + 1:                      # series for P, then Q = 1 - P
        ap, s, d = a, 1.0 / a, 1.0 / a
        for _ in range(500):
            ap += 1
            d *= x / ap
            s += d
            if abs(d) < abs(s) * 1e-15:
                break
        return max(0.0, 1.0 - s * math.exp(-x + a * math.log(x) - gln))
    b = x + 1 - a                      # continued fraction for Q
    c, d = 1e300, 1.0 / b
    h = d
    for i in range(1, 500):
        an = -i * (i - a)
        b += 2
        d = an * d + b
        d = 1e-300 if abs(d) < 1e-300 else d
        c = b + an / c
        c = 1e-300 if abs(c) < 1e-300 else c
        d = 1.0 / d
        de = d * c
        h *= de
        if abs(de - 1) < 1e-15:
            break
    return math.exp(-x + a * math.log(x) - gln) * h


def binom_sf(k: int, n: int, p: float) -> float:
    """P(X >= k) for X ~ Binomial(n, p)."""
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    logs = [math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1)
            + i * math.log(p) + (n - i) * math.log1p(-p) for i in range(k, n + 1)]
    m = max(logs)
    return min(1.0, math.exp(m) * sum(math.exp(v - m) for v in logs))


# ---------- the four components ----------
def drift_z(r: np.ndarray) -> float:
    s2 = float((r ** 2).sum())
    return float(r.sum()) / math.sqrt(s2) if s2 > 0 else 0.0


def vr_z(r: np.ndarray, q: int = 5):
    """Lo and MacKinlay (1988) variance ratio with their heteroskedasticity-robust z*(q)."""
    n = len(r)
    mu = r.mean()
    e = r - mu
    e2 = e ** 2
    s2a = e2.sum() / n
    if s2a <= 0:
        return 0.0, 1.0
    rq = np.convolve(r, np.ones(q), "valid")
    s2c = ((rq - q * mu) ** 2).sum() / (q * len(rq))
    vr = s2c / s2a
    den = e2.sum() ** 2
    theta = 0.0
    for j in range(1, q):
        theta += (2 * (q - j) / q) ** 2 * n * (e2[j:] * e2[:-j]).sum() / den
    return float(math.sqrt(n) * (vr - 1) / math.sqrt(theta)) if theta > 0 else 0.0, float(vr)


def arch_p(r: np.ndarray, p: int = 5) -> float:
    """Engle (1982) ARCH-LM test."""
    e2 = (r - r.mean()) ** 2
    y = e2[p:]
    if y.var() <= 0:
        return 1.0
    X = np.column_stack([np.ones(len(y))] + [e2[p - k:-k] for k in range(1, p + 1)])
    b, *_ = np.linalg.lstsq(X, y, rcond=None)
    r2 = 1 - (y - X @ b).var() / y.var()
    return chi2_sf(len(y) * max(r2, 0.0), p)


def pe_p(r: np.ndarray, d: int = 3) -> float:
    """Bandt and Pompe (2002) permutation entropy on non-overlapping blocks.
    Ties (flat steps, common on low-volatility bars) are broken at random so they do not bias the test."""
    N = len(r) // d
    if N < 10:
        return 1.0
    blocks = r[:N * d].reshape(N, d)
    jitter = np.random.default_rng(len(r)).random(blocks.shape) * 1e-12 * (np.abs(blocks).max() + 1e-300)
    codes = np.argsort(blocks + jitter, axis=1) @ (d ** np.arange(d))
    _, counts = np.unique(codes, return_counts=True)
    K = math.factorial(d)
    pr = counts / N
    H = float(-(pr * np.log(pr)).sum())
    return chi2_sf(2 * N * (math.log(K) - H), K - 1)


def _z(p: float) -> float:
    return norm_isf(min(max(p, 1e-300), 1.0))


def index(r: np.ndarray) -> Dict[str, float]:
    r = np.asarray(r, float)
    zd = drift_z(r)
    zv, vr = vr_z(r)
    pD = 2 * norm_sf(abs(zd))
    pA = 2 * norm_sf(abs(zv))
    pV = arch_p(r)
    pH = pe_p(r)
    z = [_z(pD), _z(pA), _z(pV), _z(pH)]
    return {"R_dir": (z[0] + z[1]) / math.sqrt(2), "R_shape": (z[2] + z[3]) / math.sqrt(2),
            "R_all": sum(z) / 2, "zD": zd, "zA": zv, "VR": vr, "pD": pD, "pA": pA, "pV": pV, "pH": pH}


def lean_estimate(r: np.ndarray, last: float) -> float:
    """Estimated next-step lean: window mean plus one-step memory times the last move's deviation."""
    m = float(r.mean())
    c = r - m
    den = float((c ** 2).sum())
    phi = float((c[1:] * c[:-1]).sum() / den) if den > 0 else 0.0
    return m + phi * (last - m)


def threshold(alpha: float) -> float:
    return norm_isf(alpha)
