"""Run every candidate through the gates and write the reports.

    python3 run_all.py --build-cache     # once, builds 5-minute bars from the 1-minute files
    python3 run_all.py                   # runs the gates, writes reports/ and EA_CATALOG.md
"""
import argparse
import json
import os
import sys

import numpy as np
import pandas as pd

import candidates as C
import data
import gates as G

RECENT_START = pd.Timestamp("2020-05-15", tz="UTC")   # strictly after the held-back years
HERE = os.path.dirname(os.path.abspath(__file__))
REP = os.path.join(HERE, "reports")


def registry(bars, daily, hmm_params):
    """(idea, market, setting, function that returns trades for a given bars/daily pair)."""
    R = []
    for stop in ("opposite", "mid"):
        for ex in (960, 1200):
            v = f"stop={stop},exit={ex // 60}:00"
            R.append(("gold_breakout", "XAUUSD", v,
                      lambda b, d, stop=stop, ex=ex, v=v: C.gold_breakout(b, stop, ex, variant=v)))
            for st, nm in ((1, "high-vol"), (0, "low-vol")):
                vv = v + f",regime={nm}"
                R.append(("gold_breakout_hmm", "XAUUSD", vv,
                          lambda b, d, stop=stop, ex=ex, st=st, vv=vv: C.gold_breakout(
                              b, stop, ex, regime=C.hmm_states(d, hmm_params).to_dict(),
                              want_state=st, variant=vv)))
    for sw in (False, True):
        v = "skip_weekend" if sw else "every_night"
        R.append(("us100_overnight", "US100", v, lambda b, d, sw=sw, v=v: C.us100_overnight(d, sw, v)))
    for m in ("down", "bigdown", "both"):
        R.append(("overnight_reversal", "US100", m, lambda b, d, m=m: C.overnight_reversal(d, m, m)))
    for mk in ("US100", "XAUUSD", "USDJPY"):
        for both in (False, True):
            v = "long_and_short" if both else "long_only"
            R.append(("ibs_reversion", mk, v, lambda b, d, both=both, v=v: C.ibs_reversion(d, both, v)))
    for step in (5, 15):
        for lo in (False, True):
            v = f"every_{step}min," + ("long_only" if lo else "long_and_short")
            R.append(("vwap_trend", "US100", v, lambda b, d, step=step, lo=lo, v=v: C.vwap_trend(b, step, lo, v)))
    for mk in ("XAUUSD", "US100"):
        for lvl in ("prior_day", "session_range"):
            for tg in ("time", "mid"):
                v = f"level={lvl},target={tg}"
                R.append(("liquidity_sweep", mk, v,
                          lambda b, d, mk=mk, lvl=lvl, tg=tg, v=v: C.liquidity_sweep(mk, b, d, lvl, tg, v)))
    for mk in ("US100", "XAUUSD", "USDJPY"):
        for th in (5, 10):
            v = f"rsi2<{th}" + ("" if mk == "US100" else ",both_sides")
            R.append(("rsi2_pullback", mk, v, lambda b, d, th=th, mk=mk, v=v: C.rsi2_pullback(d, th, mk != "US100", v)))
        for n in (3, 4):
            v = f"{n}_in_a_row" + ("" if mk == "US100" else ",both_sides")
            R.append(("exhaustion", mk, v, lambda b, d, n=n, mk=mk, v=v: C.exhaustion(d, n, mk != "US100", v)))
    return R


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build-cache", action="store_true")
    ap.add_argument("--mt5", action="append", default=[],
                    help="use a Deriv MT5 export instead, e.g. --mt5 US100=us_tech_100_m1.csv")
    a = ap.parse_args()
    for spec in a.mt5:
        sym, path = spec.split("=", 1)
        data.cache_from_mt5(sym, path); print("cache for", sym, "now from", path)
    if a.build_cache:
        data.build_cache(); print("cache built"); return
    os.makedirs(REP, exist_ok=True)
    G.write_rules(os.path.join(REP, "gate_rules.json"))

    bars = {m: data.load(m) for m in ("XAUUSD", "US100", "USDJPY")}
    daily = {m: C.daily_for(m, bars[m]) for m in bars}
    hmm_params = C.hmm_fit_params(daily["XAUUSD"], G.DEV_END.tz_localize(None))
    recent = {}
    for mk, nm in (("XAUUSD", "XAUUSD_2020"), ("US100", "US100_2020")):
        try:
            b = data.load(nm)
            b = b[b.index >= RECENT_START]
            recent[mk] = (b, C.daily_for(mk, b))
        except FileNotFoundError:
            pass

    rows = []
    priced = {}
    for idea, mk, v, fn in registry(bars, daily, hmm_params):
        tr = fn(bars[mk], daily[mk])
        p = G.price_trades(mk, tr)
        ps = G.price_trades(mk, tr, spread_mult=1.5)
        dev = p[p.entry_time < G.DEV_END]; devs = ps[ps.entry_time < G.DEV_END]
        ok, why, st = G.gate1(dev, devs)
        priced[(idea, mk, v)] = (p, ps, fn)
        rows.append(dict(idea=idea, market=mk, setting=v, gate1=ok, gate1_why=why, dev=st))
        print(f"{idea:20s} {mk:7s} {v:40s} n={st['n']:6d} mean={st['mean']:7.2f}bp t={st['t']:5.2f} "
              f"pf={st['pf']:.2f} {'PASS' if ok else 'fail: ' + '; '.join(why)}", flush=True)

    # one setting per idea and market: the passing one with the highest t
    df = pd.DataFrame(rows)
    picks = []
    for (idea, mk), grp in df.groupby(["idea", "market"], sort=False):
        good = grp[grp.gate1]
        if len(good):
            best = good.loc[good["dev"].apply(lambda s: s["t"]).idxmax()]
            picks.append((idea, mk, best["setting"]))

    g2 = []
    for idea, mk, v in picks:
        p, ps, fn = priced[(idea, mk, v)]
        oos = p[p.entry_time >= G.DEV_END]; ooss = ps[ps.entry_time >= G.DEV_END]
        st = G.stats(oos["net_bp"], oos["entry_time"])
        sts = G.stats(ooss["net_bp"])
        pr, med = G.random_entry_p(mk, bars[mk], oos, draws=G.RULES["gate2"]["random_entry_draws"])
        pr_clock, _ = G.random_entry_p(mk, bars[mk], oos, draws=300, same_clock=True)
        bd = G.bootstrap_drawdown(oos["net_bp"]) if len(oos) > 5 else {}
        sf = G.price_trades(mk, p[["entry_time", "exit_time", "side", "entry", "exit", "variant"]].to_dict("records"), swapfree=True) if mk == "XAUUSD" else None
        sf_oos = G.stats(sf[sf.entry_time >= G.DEV_END]["net_bp"]) if sf is not None else None
        g2.append(dict(idea=idea, market=mk, setting=v, oos=st, oos_stress=sts, p_random=pr,
                       random_median_bp=med, p_random_same_clock=pr_clock, bootstrap=bd,
                       swapfree_oos=sf_oos, avg_nights=float(oos["nights"].mean()) if len(oos) else 0))
    if g2:
        adj = G.holm([r["oos"]["p"] for r in g2])
        for r, a_ in zip(g2, adj):
            r["p_holm"] = float(a_)
            why = []
            if r["oos"]["mean"] <= 0: why.append("lost money on held-back years")
            if r["p_holm"] > G.RULES["gate2"]["max_p_holm"]: why.append(f"not clear of luck after correction (p {r['p_holm']:.3f})")
            if r["p_random"] > G.RULES["gate2"]["max_p_random_entry"]: why.append(f"random trades did as well (p {r['p_random']:.3f})")
            if r["oos_stress"]["mean"] <= 0: why.append("loses money with 50% wider spread")
            r["gate2"] = len(why) == 0; r["gate2_why"] = why
            # gate 3 for gold
            r["gate3"] = None
            if r["gate2"] and r["market"] in recent:
                fn = priced[(r["idea"], r["market"], r["setting"])][2]
                b3, d3 = recent[r["market"]]
                t3 = G.price_trades(r["market"], fn(b3, d3))
                t3.to_csv(os.path.join(REP, f"trades_recent_{r['idea']}_{r['market']}.csv"), index=False)
                s3 = G.stats(t3["net_bp"], t3["entry_time"]) if len(t3) else G.stats([])
                r["recent"] = s3; r["gate3"] = s3["mean"] > 0
            print(f"GATE2 {r['idea']:20s} {r['market']:7s} {r['setting']:38s} n={r['oos']['n']:5d} "
                  f"mean={r['oos']['mean']:6.2f}bp t={r['oos']['t']:5.2f} holm={r['p_holm']:.3f} "
                  f"rand={r['p_random']:.3f} {'PASS' if r['gate2'] else 'fail: ' + '; '.join(why)}", flush=True)
    # save survivors' trades
    for r in g2:
        p = priced[(r["idea"], r["market"], r["setting"])][0]
        p.to_csv(os.path.join(REP, f"trades_{r['idea']}_{r['market']}.csv"), index=False)
    # prop lifecycle grid for anything that passed gate 2
    import lifecycle as L
    for r in g2:
        if r["gate2"]:
            p = priced[(r["idea"], r["market"], r["setting"])][0]
            oos = p[p.entry_time >= G.DEV_END]
            grid = L.grid(oos["net_bp"].values, r["oos"]["per_year"])
            txt = L.as_text(grid)
            r["lifecycle_text"] = txt
            open(os.path.join(REP, f"lifecycle_{r['idea']}_{r['market']}.txt"), "w").write(txt + "\n")
            print(txt)
    json.dump({"gate1": rows, "gate2": g2, "rules": G.RULES}, open(os.path.join(REP, "results.json"), "w"),
              indent=1, default=str)
    print("wrote", os.path.join(REP, "results.json"))


if __name__ == "__main__":
    main()
