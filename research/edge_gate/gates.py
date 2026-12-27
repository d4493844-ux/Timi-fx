"""The kill-or-keep test. The pass rules are fixed here BEFORE any result is seen,
and written to reports/gate_rules.json at the start of every run.

Plain-words version:
  Gate 1 (development years, 2005-2014): each idea gets a few published settings. A setting
          survives only if, after Deriv's spread and swap, it made money per trade, the profit is
          clearly bigger than luck (t of at least 2), wins beat losses by 10% (profit factor 1.1),
          it made money in at least 6 of every 10 years, and it still makes money with the spread
          50% wider. Only the best surviving setting of each idea goes on.
  Gate 2 (held-back years, 2015 to May 2020, never looked at before): the one chosen setting must
          make money again, beat luck after correcting for how many ideas reached this gate
          (Holm correction), beat 1,000 random trades of the same length and direction
          (Monte Carlo), and survive a 50% wider spread.
  Gate 3 (gold only, 2020-2025 from a second source): the survivor must still make money.
"""
import json
import math
import os

import numpy as np
import pandas as pd

from costs import net_bp
from sessions import count_rollovers

DEV_END = pd.Timestamp("2015-01-01", tz="UTC")
RULES = {
    "dev_period": "start of data to 2014-12-31",
    "oos_period": "2015-01-01 to 2020-05-14 (held back, run once per chosen setting)",
    "recent_check": "gold 2020-01 to end of second source",
    "gate1": {"min_trades": 100, "min_mean_net_bp": 0.0, "min_t": 2.0, "min_profit_factor": 1.10,
              "min_share_positive_years": 0.6, "spread_stress_mult": 1.5,
              "pick": "highest t among passing settings, one per idea per market"},
    "gate2": {"min_mean_net_bp": 0.0, "max_p_holm": 0.05, "max_p_random_entry": 0.05,
              "random_entry_draws": 1000, "random_entry_null": "same side and holding time, random day and time of day",
              "spread_stress_mult": 1.5},
    "gate3": {"min_mean_net_bp": 0.0},
    "costs": "costs.py: spread once per round trip, swap per 17:00 New York rollover",
}


def write_rules(path):
    with open(path, "w") as f:
        json.dump({"written_before_results": pd.Timestamp.utcnow().isoformat(), **RULES}, f, indent=2)


def price_trades(sym, trades, spread_mult=1.0, swapfree=False):
    if not trades:
        return pd.DataFrame(columns=["entry_time", "exit_time", "side", "entry", "exit", "variant",
                                     "gross_bp", "nights", "net_bp"])
    t = pd.DataFrame(trades)
    t["entry_time"] = pd.to_datetime(t["entry_time"], utc=True)
    t["exit_time"] = pd.to_datetime(t["exit_time"], utc=True)
    t["gross_bp"] = t["side"] * (t["exit"] / t["entry"] - 1) * 1e4
    t["nights"] = count_rollovers(t["entry_time"], t["exit_time"], sym)
    t["net_bp"] = net_bp(sym, t["gross_bp"], t["side"], t["nights"], spread_mult, swapfree)
    return t


def stats(x, times=None):
    x = np.asarray(x, dtype=float)
    n = len(x)
    if n < 2:
        return dict(n=n, mean=float(x.mean()) if n else 0.0, t=0.0, pf=0.0, win=0.0, p=1.0,
                    share_pos_years=0.0, per_year=0.0)
    m, s = x.mean(), x.std(ddof=1)
    t = m / (s / math.sqrt(n)) if s > 0 else 0.0
    gains, losses = x[x > 0].sum(), -x[x < 0].sum()
    from scipy.stats import t as tdist
    out = dict(n=n, mean=float(m), sd=float(s), t=float(t),
               pf=float(gains / losses) if losses > 0 else float("inf"),
               win=float((x > 0).mean()), p=float(1 - tdist.cdf(t, n - 1)))
    if times is not None:
        yr = pd.Series(x, index=pd.DatetimeIndex(times)).groupby(pd.DatetimeIndex(times).year).sum()
        out["share_pos_years"] = float((yr > 0).mean())
        span = (pd.DatetimeIndex(times).max() - pd.DatetimeIndex(times).min()).days / 365.25
        out["per_year"] = float(n / span) if span > 0 else float(n)
        out["by_year_bp"] = {int(k): round(float(v), 1) for k, v in yr.items()}
    return out


def gate1(dev_priced, dev_stress):
    g = RULES["gate1"]
    st = stats(dev_priced["net_bp"], dev_priced["entry_time"])
    st_s = stats(dev_stress["net_bp"])
    reasons = []
    if st["n"] < g["min_trades"]:
        reasons.append(f"only {st['n']} trades")
    if st["mean"] <= g["min_mean_net_bp"]:
        reasons.append("loses money after costs")
    if st["t"] < g["min_t"]:
        reasons.append(f"profit not clear of luck (t {st['t']:.2f})")
    if st["pf"] < g["min_profit_factor"]:
        reasons.append(f"profit factor {st['pf']:.2f}")
    if st.get("share_pos_years", 0) < g["min_share_positive_years"]:
        reasons.append(f"made money in only {st.get('share_pos_years', 0):.0%} of years")
    if st_s["mean"] <= 0:
        reasons.append("loses money with 50% wider spread")
    return (len(reasons) == 0), reasons, st


def random_entry_p(sym, bars, oos_trades, draws=1000, seed=7, same_clock=False):
    """Monte Carlo: keep each trade's side and holding time, move it to a random time inside the
    same period. p = share of random sets that did as well as the real trades."""
    rng = np.random.default_rng(seed)
    close = bars["close"]
    ts = close.index.values.astype("datetime64[ns]").astype(np.int64)
    px = close.values
    lo, hi = oos_trades["entry_time"].min(), oos_trades["entry_time"].max()
    mask = (close.index >= lo) & (close.index <= hi)
    cand = ts[mask]
    dur = (oos_trades["exit_time"] - oos_trades["entry_time"]).values.astype("timedelta64[ns]").astype(np.int64)
    side = oos_trades["side"].values
    real = oos_trades["net_bp"].mean()
    tod = (oos_trades["entry_time"].values.astype("datetime64[ns]").astype(np.int64)) % (86400 * 10**9)
    days = np.unique(cand // (86400 * 10**9))
    from costs import SPREAD_BP, SWAP_YEARLY
    sp = SPREAD_BP[sym]
    lng, sht = SWAP_YEARLY[sym]
    swap_n = np.where(side > 0, lng, sht) / 360 * 1e4
    nights = oos_trades["nights"].values
    means = np.empty(draws)
    for k in range(draws):
        if same_clock:
            dsel = rng.choice(days, len(side)) * 86400 * 10**9 + tod
            e_ix = np.searchsorted(ts, dsel, side="right") - 1
        else:
            e_ix = rng.choice(np.flatnonzero(mask), len(side))
        e_t = ts[np.clip(e_ix, 0, len(ts) - 1)]
        x_ix = np.searchsorted(ts, e_t + dur, side="right") - 1
        e_p = px[np.clip(e_ix, 0, len(px) - 1)]; x_p = px[np.clip(x_ix, 0, len(px) - 1)]
        g = side * (x_p / e_p - 1) * 1e4
        means[k] = (g - sp - swap_n * nights).mean()
    return float((means >= real).mean()), float(np.median(means))


def holm(pvals):
    """Holm step-down adjustment; returns adjusted p-values in the original order."""
    p = np.asarray(pvals, dtype=float)
    order = np.argsort(p)
    m = len(p)
    adj = np.empty(m)
    run = 0.0
    for rank, i in enumerate(order):
        run = max(run, (m - rank) * p[i])
        adj[i] = min(1.0, run)
    return adj


def bootstrap_drawdown(net_bp, risk_sd=0.01, draws=2000, seed=3):
    """Size each trade so one typical trade moves the account by risk_sd (1% by default).
    Returns the 5th percentile final return and the 95th percentile worst drawdown over a
    period with the same number of trades, from resampled trade orders."""
    rng = np.random.default_rng(seed)
    x = np.asarray(net_bp, dtype=float)
    lev = risk_sd / (x.std() / 1e4) if x.std() > 0 else 0
    r = x / 1e4 * lev
    fin = np.empty(draws); mdd = np.empty(draws)
    for k in range(draws):
        s = rng.choice(r, len(r))
        eq = np.cumprod(1 + s)
        fin[k] = eq[-1] - 1
        mdd[k] = (1 - eq / np.maximum.accumulate(eq)).max()
    return dict(p5_final=float(np.percentile(fin, 5)), median_final=float(np.median(fin)),
                p95_maxdd=float(np.percentile(mdd, 95)), leverage=float(lev))
