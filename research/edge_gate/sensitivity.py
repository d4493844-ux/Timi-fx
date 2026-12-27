"""Robustness look at a survivor: does it still work if the setting is nudged?
This does not decide anything (the gates already did); it shows whether the result sits on a
narrow peak (fragile) or a broad hill (sturdier).

    python3 sensitivity.py
"""
import os
import pandas as pd
import candidates as C
import data
import gates as G

REP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "reports")


def main():
    b = data.load("US100"); d = C.daily_us100_cash(b)
    q = data.load("US100_2020"); q = q[q.index >= pd.Timestamp("2020-05-15", tz="UTC")]
    dq = C.daily_us100_cash(q)
    lines = ["IBS long-only on US Tech 100: buy at the close when IBS is below the level, sell next close",
             "level | dev 2005-14: trades, avg net bp, t | held-back 2015-20: trades, avg, t | recent 2020-25 (QQQ): trades, avg, t"]
    for lo in (0.1, 0.15, 0.2, 0.25, 0.3):
        p = G.price_trades("US100", C.ibs_reversion(d, lo=lo))
        r = G.price_trades("US100", C.ibs_reversion(dq, lo=lo))
        dev = G.stats(p[p.entry_time < G.DEV_END].net_bp); oos = G.stats(p[p.entry_time >= G.DEV_END].net_bp)
        rec = G.stats(r.net_bp)
        lines.append(f"{lo:.2f} | {dev['n']}, {dev['mean']:.1f}, {dev['t']:.2f} | {oos['n']}, {oos['mean']:.1f}, {oos['t']:.2f} | "
                     f"{rec['n']}, {rec['mean']:.1f}, {rec['t']:.2f}")
    # exit variants at the 0.2 level
    lines.append("")
    lines.append("Same entry (IBS < 0.2), different exits | dev | held-back | recent")
    for name, ex, mh in (("next close", lambda x, i, p: True, 1),
                         ("first close above yesterday's high", lambda x, i, p: x.at[i, "sig_close"] > x.at[i - 1, "sig_high"], 5),
                         ("IBS above 0.8", lambda x, i, p: x.at[i, "ibs"] > 0.8, 5)):
        out = []
        for dd in (d, dq):
            x = dd.copy(); x["ibs"] = (x.sig_close - x.sig_low) / (x.sig_high - x.sig_low)
            tr = C._run_daily(x, lambda y, i: 1 if y.at[i, "ibs"] < 0.2 else 0, ex, mh, name)
            out.append(G.price_trades("US100", tr))
        p, r = out
        dev = G.stats(p[p.entry_time < G.DEV_END].net_bp); oos = G.stats(p[p.entry_time >= G.DEV_END].net_bp)
        rec = G.stats(r.net_bp)
        lines.append(f"{name} | {dev['n']}, {dev['mean']:.1f}, {dev['t']:.2f} | {oos['n']}, {oos['mean']:.1f}, {oos['t']:.2f} | "
                     f"{rec['n']}, {rec['mean']:.1f}, {rec['t']:.2f}")
    txt = "\n".join(lines)
    open(os.path.join(REP, "sensitivity_ibs_US100.txt"), "w").write(txt + "\n")
    print(txt)


if __name__ == "__main__":
    main()
