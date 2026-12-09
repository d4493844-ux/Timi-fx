"""
Tests a Setup against candle history.

A "case" is a bar close where every condition in the setup is true. The trade is entered at the
next bar's open, held until the stop, the target or the time limit, whichever comes first. If the
stop and target are both inside one candle the stop is assumed to hit first. Costs are charged as a
spread in pips. Cases are taken one at a time (a new case cannot start until the last trade exits).

The coin-flip comparison: the same trade rules (same side, stop, target, time limit, cost) started
at random bars. If random starts do as well as your conditions, the conditions add nothing.
"""
import os
import sys
from datetime import datetime, timezone
from typing import Dict, List

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # research/
from null_engine.core import (Trade, basic_metrics, decide, min_detectable_edge,  # noqa: E402
                              stability, MIN_TRADES)

from . import indicators as ind
from .candles import TF_SECONDS
from .parser import Setup

N_SIMS = 5000


def build_mask(s: Setup, d: Dict[str, np.ndarray]):
    """Boolean array: True at every bar close where all conditions hold. Also returns warm-up bars."""
    o, h, l, c = d["open"], d["high"], d["low"], d["close"]
    mask = np.ones(len(c), bool)
    warm = 50
    if s.trend:
        e = ind.ema(c, s.trend["n"])
        mask &= (c > e) if s.trend["dir"] > 0 else (c < e)
        warm = max(warm, 3 * s.trend["n"])
    if s.momentum:
        r = ind.rsi(c, s.momentum["n"])
        with np.errstate(invalid="ignore"):
            mask &= (r > s.momentum["level"]) if s.momentum["dir"] > 0 else (r < s.momentum["level"])
        warm = max(warm, 3 * s.momentum["n"])
    if s.structure:
        k, n = s.structure["kind"], s.structure["n"]
        with np.errstate(invalid="ignore"):
            if k == "breakout_high":
                mask &= c > ind.prior_max(h, n)
            elif k == "breakout_low":
                mask &= c < ind.prior_min(l, n)
            elif k == "pullback":
                e, a = ind.ema(c, n), ind.atr(h, l, c, 14)
                if s.side > 0:
                    mask &= (c >= e) & (l <= e + 0.25 * a)
                else:
                    mask &= (c <= e) & (h >= e - 0.25 * a)
        warm = max(warm, 3 * n)
    if s.volatility:
        a = ind.atr(h, l, c, s.volatility["n"])
        prev = np.full(len(a), np.nan)
        prev[5:] = a[:-5]
        with np.errstate(invalid="ignore"):
            mask &= (a > prev) if s.volatility["dir"] > 0 else (a < prev)
        warm = max(warm, 3 * s.volatility["n"])
    return mask, warm


def simulate(d, starts, side, stop_d, target_d, k, cost_price) -> Dict[str, np.ndarray]:
    """Vectorised trade simulation for many start bars. Entry is the open of bar start+1."""
    o, h, l, c = d["open"], d["high"], d["low"], d["close"]
    starts = np.asarray(starts, int)
    J = starts[:, None] + 1 + np.arange(k)[None, :]
    entry = o[starts + 1]
    Hh, Ll, Cc = h[J], l[J], c[J]
    stop_p = entry - side * stop_d
    tgt_p = entry + side * (target_d if target_d else 0.0)
    if side > 0:
        stop_hit, tgt_hit = Ll <= stop_p[:, None], Hh >= tgt_p[:, None]
    else:
        stop_hit, tgt_hit = Hh >= stop_p[:, None], Ll <= tgt_p[:, None]
    if not target_d:
        tgt_hit = np.zeros_like(tgt_hit)
    big = k + 1
    fs = np.where(stop_hit.any(1), stop_hit.argmax(1), big)
    ft = np.where(tgt_hit.any(1), tgt_hit.argmax(1), big)
    kind = np.full(len(starts), 2)
    kind[(fs <= ft) & (fs < big)] = 0   # stop (also wins a same-candle tie)
    kind[(ft < fs) & (ft < big)] = 1    # target
    exit_bar = np.where(kind == 0, fs, np.where(kind == 1, ft, k - 1))
    exit_price = np.where(kind == 0, stop_p, np.where(kind == 1, tgt_p, Cc[:, -1]))
    gross = side * (exit_price - entry)
    return {"entry": entry, "gross": gross, "net": gross - cost_price, "kind": kind,
            "exit_idx": starts + 1 + exit_bar}


def pick_sequential(signals: np.ndarray, exit_idx: np.ndarray) -> np.ndarray:
    chosen, last_exit = [], -1
    for i, s in enumerate(signals):
        if s >= last_exit:
            chosen.append(i)
            last_exit = exit_idx[i]
    return np.array(chosen, int)


def _kind_pct(kind: np.ndarray) -> Dict[str, float]:
    n = max(len(kind), 1)
    return {"target": 100.0 * np.sum(kind == 1) / n, "stop": 100.0 * np.sum(kind == 0) / n,
            "time": 100.0 * np.sum(kind == 2) / n}


def market_read(d, s: Setup) -> Dict:
    """The bot's own view of the latest bars, made without looking at the user's side."""
    o, h, l, c = d["open"], d["high"], d["low"], d["close"]
    e20, e50 = ind.ema(c, 20), ind.ema(c, 50)
    r = ind.rsi(c, 14)[-1]
    a = ind.atr(h, l, c, 14)
    move20 = (c[-1] - c[-21]) / a[-1] if len(c) > 21 and a[-1] > 0 else 0.0
    score = (1 if e20[-1] > e50[-1] else -1) + (1 if c[-1] > e50[-1] else -1) \
        + (1 if r > 55 else -1 if r < 45 else 0) + (1 if move20 > 1 else -1 if move20 < -1 else 0)
    lean = "UP" if score >= 2 else "DOWN" if score <= -2 else "NEUTRAL"
    aligned = None if lean == "NEUTRAL" else (lean == "UP") == (s.side > 0)
    return {"lean": lean, "score": int(score), "rsi": float(r), "atr_pips": float(a[-1] / s.pip),
            "atr_vs_avg": float(a[-1] / np.nanmean(a[-50:])), "move20_atr": float(move20),
            "ema20_above_ema50": bool(e20[-1] > e50[-1]), "aligned": aligned,
            "as_of": datetime.fromtimestamp(float(d["epoch"][-1]), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}


def run_check(s: Setup, d: Dict[str, np.ndarray], n_sims: int = N_SIMS, seed: int = 7) -> Dict:
    if s.errors:
        raise ValueError("; ".join(s.errors))
    N, k = len(d["close"]), s.valid_bars
    cost_price = s.cost_pips * s.pip
    mask, warm = build_mask(s, d)
    eligible = np.zeros(N, bool)
    eligible[warm:N - k - 1] = True
    res: Dict = {"bars": N, "first": datetime.fromtimestamp(float(d["epoch"][0]), timezone.utc).strftime("%Y-%m-%d"),
                 "last": datetime.fromtimestamp(float(d["epoch"][-1]), timezone.utc).strftime("%Y-%m-%d"),
                 "signals": int(np.sum(mask & eligible)), "read": market_read(d, s)}
    if eligible.sum() < 100:
        res.update(verdict="TOO FEW TRADES", cases=0, explanation="Not enough history to test anything.")
        return res
    all_idx = np.flatnonzero(eligible)
    allsim = simulate(d, all_idx, s.side, s.stop_distance, s.target_distance, k, cost_price)
    sig_idx = np.flatnonzero(mask & eligible)
    if len(sig_idx) == 0:
        res.update(cases=0, verdict="TOO FEW TRADES", explanation="The conditions were never all true in this history.")
        return res
    pos = np.searchsorted(all_idx, sig_idx)
    chosen = pick_sequential(sig_idx, allsim["exit_idx"][pos])
    sel = pos[chosen]
    net, gross, kind, entry = (allsim[x][sel] for x in ("net", "gross", "kind", "entry"))
    trades: List[Trade] = [Trade(int(all_idx[i]), int(allsim["exit_idx"][i]), s.side,
                                 float(gross[j] / entry[j]), float(net[j] / entry[j]))
                           for j, i in enumerate(sel)]
    m = basic_metrics(trades)
    res.update(cases=len(trades), metrics=m, kind_pct=_kind_pct(kind),
               base_kind_pct=_kind_pct(allsim["kind"]),
               expectancy_pips=float(net.mean() / s.pip), expectancy_r=float(net.mean() / s.stop_distance),
               avg_win_pips=float(net[net > 0].mean() / s.pip) if (net > 0).any() else 0.0,
               avg_loss_pips=float(net[net <= 0].mean() / s.pip) if (net <= 0).any() else 0.0,
               all_bars_expectancy_pips=float(allsim["net"].mean() / s.pip),
               total_pips=float(net.sum() / s.pip), cost_pips=s.cost_pips)
    p, chunks, mde = None, [], None
    if len(trades) >= MIN_TRADES:
        rng = np.random.default_rng(seed)
        pool, m_n, real, beat, done = allsim["net"], len(trades), float(net.mean()), 0, 0
        while done < n_sims:
            b = min(500, n_sims - done)
            beat += int(np.sum(pool[rng.integers(0, len(pool), (b, m_n))].mean(axis=1) >= real))
            done += b
        p = (1 + beat) / (n_sims + 1)
        chunks = stability(trades)
        mde = float(min_detectable_edge(net) / s.pip)
    res.update(p_value=p, time_chunks=[x * entry.mean() / s.pip for x in chunks], min_detectable_pips=mde)
    label, why = decide(m, p, chunks, mde)
    res.update(verdict=label, explanation=why)
    return res
