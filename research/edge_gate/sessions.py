"""Time helpers. Price data is in UTC; sessions are defined in local exchange time."""
import numpy as np
import pandas as pd

NY = "America/New_York"
LDN = "Europe/London"


def with_local(df, tz):
    out = df.copy()
    lt = out.index.tz_convert(tz)
    out["lt"] = lt
    out["ldate"] = lt.normalize().tz_localize(None)
    out["lmin"] = lt.hour * 60 + lt.minute
    return out


def trade_date_ny17(index):
    """Gold/FX 'day' runs 17:00 New York to 17:00 New York; label it by the date it ends."""
    lt = index.tz_convert(NY)
    d = (lt + pd.Timedelta(hours=7)).normalize().tz_localize(None)
    return d


def count_rollovers(entry_utc, exit_utc, sym):
    """Number of swap nights charged between entry and exit (17:00 New York rollovers),
    with the triple night counted as 3. Saturday and Sunday have no rollover of their own."""
    from costs import TRIPLE_DAY
    e = pd.DatetimeIndex(entry_utc).tz_convert(NY)
    x = pd.DatetimeIndex(exit_utc).tz_convert(NY)
    # shift so a 17:00 New York rollover lands on midnight; then a rollover on NY date d sits
    # between shifted labels d and d+1
    es = (e + pd.Timedelta(hours=7)).tz_localize(None).normalize().values.astype("datetime64[D]")
    xs = (x + pd.Timedelta(hours=7)).tz_localize(None).normalize().values.astype("datetime64[D]")
    xs = np.maximum(xs, es)
    wk = np.busday_count(es, xs)
    mask = [0] * 7
    mask[TRIPLE_DAY[sym]] = 1
    tri = np.busday_count(es, xs, weekmask=mask)
    return (wk + 2 * tri).astype(float)
