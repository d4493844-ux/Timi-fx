"""The candidate ideas, each written the way the public papers and blogs describe them.

Every function returns a list of trades: dict(entry_time, exit_time, side, entry, exit, variant).
Times are UTC. Prices are the 5-minute bar prices at those times. No trade uses a price it could
not have seen at the moment it was placed.
"""
import numpy as np
import pandas as pd

from sessions import NY, LDN, with_local, trade_date_ny17

FIVE = pd.Timedelta("5min")


# ---------------------------------------------------------------- daily bars
def daily_us100_cash(df):
    """US Tech 100 cash session 09:30-16:00 New York. Signal values use bars up to 15:55;
    entry price is the 15:55 bar close (16:00). Next-day exits use the 09:30 open."""
    d = with_local(df, NY)
    d = d[(d.lmin >= 570) & (d.lmin < 960)]
    g = d.groupby("ldate")
    cnt = g.size()
    first_min = g["lmin"].min()
    last_min = g["lmin"].max()
    sig = d[d.lmin <= 950].groupby("ldate")
    out = pd.DataFrame({
        "open": g["open"].first(),
        "open_time": g.apply(lambda x: x.index[0], include_groups=False),
        "sig_high": sig["high"].max(), "sig_low": sig["low"].min(), "sig_close": sig["close"].last(),
        "entry_px": g["close"].last(),
        "entry_time": g.apply(lambda x: x.index[-1] + FIVE, include_groups=False),
    })
    ok = (cnt >= 70) & (first_min == 570) & (last_min == 955)
    return out[ok].dropna()


def daily_ny17(df):
    """Gold and FX day: 17:00 New York to 17:00 New York, labelled by the day it ends.
    Signal values use bars up to 16:50; entry is the 16:50 bar close (16:55), before rollover."""
    d = df.copy()
    d["tdate"] = trade_date_ny17(d.index)
    lt = d.index.tz_convert(NY)
    d["lmin"] = lt.hour * 60 + lt.minute
    d = d[d["tdate"].dt.dayofweek < 5]
    g = d.groupby("tdate")
    cnt = g.size()
    sig = d[~((d.lmin >= 1010) & (d.lmin < 1020))].groupby("tdate")
    last = d[(d.lmin >= 1005) & (d.lmin < 1015)].groupby("tdate")
    out = pd.DataFrame({
        "open": g["open"].first(),
        "open_time": g.apply(lambda x: x.index[0], include_groups=False),
        "sig_high": sig["high"].max(), "sig_low": sig["low"].min(), "sig_close": sig["close"].last(),
        "entry_px": last["close"].last(),
        "entry_time": last.apply(lambda x: x.index[-1] + FIVE, include_groups=False),
    })
    return out[cnt >= 200].dropna()


def daily_for(sym, df):
    return daily_us100_cash(df) if sym == "US100" else daily_ny17(df)


# ---------------------------------------------------------------- HMM regime filter
def _hmm_fit(x, iters=200, seed=0):
    """Two-state Gaussian hidden Markov model fitted by Baum-Welch (EM)."""
    rng = np.random.default_rng(seed)
    n = len(x)
    mu = np.array([x.mean(), x.mean()])
    sd = np.array([x.std() * 0.6, x.std() * 1.6])
    A = np.array([[0.97, 0.03], [0.03, 0.97]])
    pi = np.array([0.5, 0.5])
    for _ in range(iters):
        B = np.exp(-0.5 * ((x[:, None] - mu) / sd) ** 2) / (sd * np.sqrt(2 * np.pi)) + 1e-300
        al = np.zeros((n, 2)); c = np.zeros(n)
        al[0] = pi * B[0]; c[0] = al[0].sum(); al[0] /= c[0]
        for t in range(1, n):
            al[t] = (al[t - 1] @ A) * B[t]; c[t] = al[t].sum(); al[t] /= c[t]
        be = np.zeros((n, 2)); be[-1] = 1
        for t in range(n - 2, -1, -1):
            be[t] = (A @ (B[t + 1] * be[t + 1])) / c[t + 1]
        gam = al * be; gam /= gam.sum(1, keepdims=True)
        xi = np.zeros((2, 2))
        for t in range(n - 1):
            m = al[t][:, None] * A * (B[t + 1] * be[t + 1])[None, :]
            xi += m / m.sum()
        pi = gam[0]
        A = xi / xi.sum(1, keepdims=True)
        mu = (gam * x[:, None]).sum(0) / gam.sum(0)
        sd = np.sqrt((gam * (x[:, None] - mu) ** 2).sum(0) / gam.sum(0))
    return mu, sd, A, pi


def hmm_fit_params(daily, dev_end):
    """Fit the two-state model on the development years only."""
    r = np.log(daily["entry_px"]).diff().dropna() * 100
    return _hmm_fit(r[r.index < dev_end].values)


def hmm_states(daily, params):
    """Forward filter only (no peeking ahead). For each day, the regime known at the start of
    that day from yesterday's close: 1 = high-volatility state, 0 = low-volatility state."""
    mu, sd, A, pi = params
    r = np.log(daily["entry_px"]).diff().dropna() * 100
    hi = int(np.argmax(sd))
    x = r.values
    B = np.exp(-0.5 * ((x[:, None] - mu) / sd) ** 2) / (sd * np.sqrt(2 * np.pi)) + 1e-300
    al = np.zeros((len(x), 2)); al[0] = pi * B[0]; al[0] /= al[0].sum()
    for t in range(1, len(x)):
        al[t] = (al[t - 1] @ A) * B[t]; al[t] /= al[t].sum()
    state_after = pd.Series((al[:, hi] > 0.5).astype(int), index=r.index)
    return state_after.shift(1).dropna().astype(int)


# ---------------------------------------------------------------- A. gold session breakout
def gold_breakout(df, stop_mode="opposite", exit_min=16 * 60, regime=None, want_state=None,
                  variant=""):
    """Asian range breakout (common public form; see Nambala 2026 MQL5 test).
    Range = 00:00-07:00 London. First 5-minute close outside the range between 07:00 and 12:00
    London -> trade in that direction at the next bar's open. Stop at the other side of the range
    ('opposite') or the middle ('mid'). Exit at exit_min London time if not stopped."""
    d = with_local(df, LDN)
    trades = []
    o = d["open"].values; h = d["high"].values; l = d["low"].values; c = d["close"].values
    lm = d["lmin"].values; idx = d.index
    days = d.groupby("ldate").indices
    for day, ix in days.items():
        if day.dayofweek >= 5:
            continue
        if regime is not None:
            st = regime.get(day)
            if st is None or st != want_state:
                continue
        rng = ix[lm[ix] < 420]
        if len(rng) < 60:
            continue
        rh, rl = h[rng].max(), l[rng].min()
        if rh <= rl:
            continue
        sess = ix[(lm[ix] >= 420) & (lm[ix] < exit_min)]
        pos = 0; stop = np.nan; ent = np.nan; et = None
        for k, j in enumerate(sess):
            if pos == 0:
                if lm[j] >= 720 or k + 1 >= len(sess):
                    if lm[j] >= 720:
                        break
                    continue
                if c[j] > rh or c[j] < rl:
                    pos = 1 if c[j] > rh else -1
                    nj = sess[k + 1]
                    ent = o[nj]; et = idx[nj]
                    stop = (rl if pos > 0 else rh) if stop_mode == "opposite" else (rh + rl) / 2
                    if (pos > 0 and ent <= stop) or (pos < 0 and ent >= stop):
                        pos = 0
                        break
                continue
            # in position: check the stop on this bar (entry bar included)
            if idx[j] < et:
                continue
            if pos > 0 and l[j] <= stop:
                trades.append(dict(entry_time=et, exit_time=idx[j] + FIVE, side=1, entry=ent,
                                   exit=min(o[j], stop), variant=variant)); pos = 0; break
            if pos < 0 and h[j] >= stop:
                trades.append(dict(entry_time=et, exit_time=idx[j] + FIVE, side=-1, entry=ent,
                                   exit=max(o[j], stop), variant=variant)); pos = 0; break
        if pos != 0:
            j = sess[-1]
            trades.append(dict(entry_time=et, exit_time=idx[j] + FIVE, side=pos, entry=ent,
                               exit=c[j], variant=variant))
    return trades


# ---------------------------------------------------------------- B. US100 overnight hold
def us100_overnight(daily, skip_weekend=False, variant=""):
    """Buy at the 16:00 New York close, sell at the next 09:30 open (overnight drift;
    Cooper, Cliff and Gulen 2008; Kelly and Clark 2011)."""
    t = []
    dd = daily.reset_index()
    for i in range(len(dd) - 1):
        a, b = dd.iloc[i], dd.iloc[i + 1]
        if skip_weekend and (b["ldate"] - a["ldate"]).days > 1:
            continue
        if (b["ldate"] - a["ldate"]).days > 4:
            continue
        t.append(dict(entry_time=a["entry_time"], exit_time=b["open_time"], side=1,
                      entry=a["entry_px"], exit=b["open"], variant=variant))
    return t


# ---------------------------------------------------------------- C. overnight reversal
def overnight_reversal(daily, mode="down", variant=""):
    """After a down cash session, hold overnight (intraday losers bounce overnight;
    Lou, Polk and Skouras 2019, index-level form). mode: 'down' long if day < 0;
    'bigdown' long if day < -0.5 x 20-day sd; 'both' long after down days, short after up days."""
    dd = daily.copy()
    dd["r"] = dd["sig_close"] / dd["open"] - 1
    dd["sd20"] = dd["r"].rolling(20).std().shift(1)
    dd = dd.reset_index()
    t = []
    for i in range(len(dd) - 1):
        a, b = dd.iloc[i], dd.iloc[i + 1]
        if (b["ldate"] - a["ldate"]).days > 4:
            continue
        side = 0
        if mode == "down" and a["r"] < 0:
            side = 1
        elif mode == "bigdown" and a["r"] < -0.5 * a["sd20"]:
            side = 1
        elif mode == "both":
            side = 1 if a["r"] < 0 else -1
        if side:
            t.append(dict(entry_time=a["entry_time"], exit_time=b["open_time"], side=side,
                          entry=a["entry_px"], exit=b["open"], variant=variant))
    return t


# ---------------------------------------------------------------- daily state machines
def _run_daily(daily, enter_fn, exit_fn, max_hold, variant):
    dd = daily.reset_index(drop=True)
    t = []
    pos = 0; i0 = None
    for i in range(len(dd)):
        if pos != 0:
            held = i - i0
            if exit_fn(dd, i, pos) or held >= max_hold:
                a, b = dd.iloc[i0], dd.iloc[i]
                t.append(dict(entry_time=a["entry_time"], exit_time=b["entry_time"], side=pos,
                              entry=a["entry_px"], exit=b["entry_px"], variant=variant))
                pos = 0
            else:
                continue
        s = enter_fn(dd, i)
        if s:
            pos = s; i0 = i
    return t


def ibs_reversion(daily, both_sides=False, variant="", lo=0.2):
    """Internal Bar Strength = (close - low) / (high - low). Buy when IBS < 0.2, sell next day
    (Pagonidis 2013). both_sides also sells when IBS > 0.8."""
    dd = daily.copy()
    dd["ibs"] = (dd.sig_close - dd.sig_low) / (dd.sig_high - dd.sig_low)

    def ent(x, i):
        v = x.at[i, "ibs"]
        if v < lo:
            return 1
        if both_sides and v > 1 - lo:
            return -1
        return 0
    return _run_daily(dd, ent, lambda x, i, p: True, 1, variant)


def _rsi(s, n):
    d = s.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn)


def rsi2_pullback(daily, th=10, both_sides=False, variant=""):
    """Connors RSI(2) pullback: in an uptrend (close above its 200-day average) buy when RSI(2)
    is below th; sell when the close rises above its 5-day average; at most 10 days."""
    dd = daily.copy()
    s = dd["sig_close"]
    dd["sma200"] = s.rolling(200).mean(); dd["sma5"] = s.rolling(5).mean(); dd["rsi2"] = _rsi(s, 2)
    dd = dd.dropna(subset=["sma200"])

    def ent(x, i):
        if x.at[i, "sig_close"] > x.at[i, "sma200"] and x.at[i, "rsi2"] < th:
            return 1
        if both_sides and x.at[i, "sig_close"] < x.at[i, "sma200"] and x.at[i, "rsi2"] > 100 - th:
            return -1
        return 0

    def ex(x, i, p):
        return (x.at[i, "sig_close"] > x.at[i, "sma5"]) if p > 0 else (x.at[i, "sig_close"] < x.at[i, "sma5"])
    return _run_daily(dd, ent, ex, 10, variant)


def exhaustion(daily, n=3, both_sides=False, variant=""):
    """N lower closes in a row -> buy, sell on the first higher close or after 5 days
    (Connors and Alvarez, 'consecutive down days'). both_sides mirrors it after N higher closes."""
    dd = daily.copy()
    ch = np.sign(dd["sig_close"].diff())
    dd["dn"] = ch.lt(0).astype(int).groupby((~ch.lt(0)).cumsum()).cumsum()
    dd["up"] = ch.gt(0).astype(int).groupby((~ch.gt(0)).cumsum()).cumsum()
    dd["chg"] = ch

    def ent(x, i):
        if x.at[i, "dn"] >= n:
            return 1
        if both_sides and x.at[i, "up"] >= n:
            return -1
        return 0

    def ex(x, i, p):
        return x.at[i, "chg"] > 0 if p > 0 else x.at[i, "chg"] < 0
    return _run_daily(dd, ent, ex, 5, variant)


# ---------------------------------------------------------------- E. VWAP trend (US100)
def vwap_trend(df, step=5, long_only=False, variant=""):
    """Zarattini and Aziz 2023 (QQQ): during the cash session be long when price is above the
    session VWAP and short when below; flat at the close. Uses tick volume as the weight.
    step = how often (minutes) the position may change."""
    d = with_local(df, NY)
    d = d[(d.lmin >= 570) & (d.lmin < 960)]
    t = []
    for day, x in d.groupby("ldate"):
        if len(x) < 70:
            continue
        tp = (x.high + x.low + x.close) / 3
        vol = x.volume.replace(0, 1)
        vwap = (tp * vol).cumsum() / vol.cumsum()
        c = x.close.values; vw = vwap.values; lm = x.lmin.values; ix = x.index
        pos = 0; ent = 0; et = None
        for k in range(len(x)):
            end_min = lm[k] + 5
            last = k == len(x) - 1
            want = pos
            if (end_min % step == 0) and not last:
                want = 1 if c[k] > vw[k] else (-1 if c[k] < vw[k] else 0)
                if long_only and want < 0:
                    want = 0
            if last:
                want = 0
            if want != pos:
                if pos != 0:
                    t.append(dict(entry_time=et, exit_time=ix[k] + FIVE, side=pos, entry=ent,
                                  exit=c[k], variant=variant))
                pos = want
                if pos != 0:
                    ent = c[k]; et = ix[k] + FIVE
    return t


# ---------------------------------------------------------------- F. liquidity sweep
def liquidity_sweep(sym, df, daily, level="prior_day", target="time", variant=""):
    """Price pokes past a well-watched level (yesterday's high/low, or the Asian / overnight range)
    and the same 5-minute bar closes back inside -> trade back the other way at the next open.
    Stop just past the poke's extreme. Target: the middle of the reference range ('mid') or the
    session end ('time'). One trade a day."""
    if sym == "US100":
        d = with_local(df, NY); start, stop_entry, end = 575, 900, 960   # 09:35-15:00, out 16:00
        pre_lo, pre_hi = 0, 570                                            # overnight 00:00-09:30
    else:
        d = with_local(df, LDN); start, stop_entry, end = 420, 960, 1200   # 07:00-16:00, out 20:00
        pre_lo, pre_hi = 0, 420                                            # Asia 00:00-07:00
    prev = daily[["sig_high", "sig_low"]].copy()
    prev.index = pd.DatetimeIndex(prev.index)
    o = d.open.values; h = d.high.values; l = d.low.values; c = d.close.values
    lm = d.lmin.values; idx = d.index
    t = []
    dates = list(prev.index)
    pos_of = {dt: i for i, dt in enumerate(dates)}
    for day, ix in d.groupby("ldate").indices.items():
        if day.dayofweek >= 5:
            continue
        if level == "prior_day":
            # the most recent completed day strictly before today
            k = prev.index.searchsorted(day) - 1
            if k < 0:
                continue
            hi, lo = prev.iloc[k]["sig_high"], prev.iloc[k]["sig_low"]
            if (day - prev.index[k]).days > 4:
                continue
        else:
            pre = ix[(lm[ix] >= pre_lo) & (lm[ix] < pre_hi)]
            if len(pre) < 30:
                continue
            hi, lo = h[pre].max(), l[pre].min()
        mid = (hi + lo) / 2
        sess = ix[(lm[ix] >= start) & (lm[ix] < end)]
        pos = 0
        for kk, j in enumerate(sess):
            if pos == 0:
                if lm[j] >= stop_entry or kk + 1 >= len(sess):
                    break
                if h[j] > hi and c[j] < hi:
                    pos, stp = -1, h[j]
                elif l[j] < lo and c[j] > lo:
                    pos, stp = 1, l[j]
                else:
                    continue
                nj = sess[kk + 1]; ent = o[nj]; et = idx[nj]
                if (pos < 0 and ent >= stp) or (pos > 0 and ent <= stp):
                    pos = 0; break
                if target == "mid" and ((pos < 0 and ent <= mid) or (pos > 0 and ent >= mid)):
                    pos = 0; break
                continue
            if idx[j] < et:
                continue
            if pos < 0:
                if h[j] >= stp:
                    t.append(dict(entry_time=et, exit_time=idx[j] + FIVE, side=-1, entry=ent, exit=max(o[j], stp), variant=variant)); pos = 9; break
                if target == "mid" and l[j] <= mid:
                    t.append(dict(entry_time=et, exit_time=idx[j] + FIVE, side=-1, entry=ent, exit=min(o[j], mid), variant=variant)); pos = 9; break
            else:
                if l[j] <= stp:
                    t.append(dict(entry_time=et, exit_time=idx[j] + FIVE, side=1, entry=ent, exit=min(o[j], stp), variant=variant)); pos = 9; break
                if target == "mid" and h[j] >= mid:
                    t.append(dict(entry_time=et, exit_time=idx[j] + FIVE, side=1, entry=ent, exit=max(o[j], mid), variant=variant)); pos = 9; break
        if pos in (1, -1):
            j = sess[-1]
            t.append(dict(entry_time=et, exit_time=idx[j] + FIVE, side=pos, entry=ent, exit=c[j], variant=variant))
    return t
