"""Plain text report, short lines so it reads well in Telegram."""
from typing import Dict

from .parser import Setup

LABELS = {"TOO FEW TRADES": "TOO FEW CASES"}


def _f(x, d=1):
    return "n/a" if x is None else f"{x:.{d}f}"


def format_setup(s: Setup) -> str:
    side = "BUY" if s.side > 0 else "SELL"
    L = [f"{s.pair} {s.tf} {side}",
         f"entry {s.entry}  stop {s.stop} ({_f(s.stop_distance / s.pip, 0)} pips)"
         + (f"  target {s.entry + s.side * s.target_distance:.5g} ({_f(s.target_distance / s.pip, 0)} pips)"
            if s.target_distance else "  no target"),
         f"time limit {s.valid_hours:g}h = {s.valid_bars} bar(s)"]
    conds = []
    if s.trend:
        conds.append(f"price {'above' if s.trend['dir'] > 0 else 'below'} EMA({s.trend['n']})")
    if s.momentum:
        conds.append(f"RSI({s.momentum['n']}) {'above' if s.momentum['dir'] > 0 else 'below'} {s.momentum['level']:g}")
    if s.structure:
        k = s.structure["kind"]
        conds.append({"breakout_high": f"close above prior {s.structure['n']}-bar high",
                      "breakout_low": f"close below prior {s.structure['n']}-bar low",
                      "pullback": f"pullback to EMA({s.structure['n']})"}[k])
    if s.volatility:
        conds.append(f"ATR({s.volatility['n']}) {'expanding' if s.volatility['dir'] > 0 else 'contracting'}")
    L.append("conditions: " + "; ".join(conds))
    return "\n".join(L)


def format_errors(s: Setup) -> str:
    L = ["I could not run this yet:"] + [f"- {e}" for e in s.errors]
    if s.assumptions:
        L += ["", "Assumed so far:"] + [f"- {a}" for a in s.assumptions]
    L += ["", "Fix those lines and send it again. /template gives the blank form."]
    return "\n".join(L)


def format_result(s: Setup, r: Dict) -> str:
    verdict = LABELS.get(r["verdict"], r["verdict"])
    rd = r["read"]
    L = ["TESTED", format_setup(s), ""]
    if s.assumptions:
        L += ["Assumed:"] + [f"- {a}" for a in s.assumptions] + [""]
    if s.warnings:
        L += ["Not tested:"] + [f"- {w}" for w in s.warnings] + [""]
    L += [f"VERDICT: {verdict}"]
    why = r["explanation"]
    if r["verdict"] == "TOO FEW TRADES":
        why = (f"Only {r.get('cases', 0)} past cases in {r['bars']} bars ({r['first']} to {r['last']}). "
               f"At least 30 are needed. More history or fewer conditions would help. "
               "This is missing evidence, not evidence against.")
    L += [why, ""]
    L += [f"History: {r['bars']} bars, {r['first']} to {r['last']}",
          f"Conditions true on {r['signals']} bars, {r.get('cases', 0)} separate trades taken"]
    if r.get("cases"):
        m = r["metrics"]
        k, b = r["kind_pct"], r["base_kind_pct"]
        L += ["", "How the trades ended",
              f"  target {_f(k['target'], 0)}%  stop {_f(k['stop'], 0)}%  time limit {_f(k['time'], 0)}%",
              f"  (any random start: target {_f(b['target'], 0)}%, stop {_f(b['stop'], 0)}%, time {_f(b['time'], 0)}%)"]
        atr_p = rd["atr_pips"]
        if atr_p > 0 and s.stop_distance / s.pip > 10 * atr_p:
            L.append(f"  Your stop is {_f(s.stop_distance / s.pip / atr_p, 0)}x the current average candle range "
                     f"({_f(atr_p, 1)} pips), so it is almost never touched.")
        if k["time"] >= 80:
            L += ["  Most trades ended on the time limit, so your stop and target barely matter.",
                  "  This is really a test of holding this setup for the time limit."]
        be = m["breakeven_win_rate"]
        L += ["", "Results after costs (spread " + _f(r["cost_pips"], 1) + " pips)",
              f"  win rate {_f(100 * m['win_rate'], 1)}%  (break-even {_f(100 * be, 1) if be else 'n/a'}%)",
              f"  average win {_f(r['avg_win_pips'])} pips, average loss {_f(r['avg_loss_pips'])} pips",
              f"  expectancy {_f(r['expectancy_pips'], 2)} pips per trade ({_f(r['expectancy_r'], 3)} R)",
              f"  profit factor {_f(m['profit_factor'], 2)}, longest losing streak {m['longest_losing_streak']}",
              f"  total {_f(r['total_pips'], 0)} pips over {r['cases']} trades"]
        if r.get("p_value") is not None:
            L += ["", "Coin flip comparison",
                  f"  random starts with the same rules: {_f(r['all_bars_expectancy_pips'], 2)} pips per trade",
                  f"  your conditions: {_f(r['expectancy_pips'], 2)} pips per trade",
                  f"  chance random starts match or beat you: {_f(100 * r['p_value'], 1)}%",
                  f"  profit by time third (pips per trade): " + ", ".join(_f(x, 2) for x in r["time_chunks"]),
                  f"  with {r['cases']} trades only an edge of {_f(r['min_detectable_pips'], 2)}+ pips per trade can be reliably detected"]
    L += ["", f"My own read at {rd['as_of']} (made without looking at your side)",
          f"  leans {rd['lean']}; RSI(14) {_f(rd['rsi'], 0)}, ATR(14) {_f(rd['atr_pips'], 1)} pips, "
          f"last 20 bars moved {_f(rd['move20_atr'], 1)} ATR",
          "  " + ("agrees with your side" if rd["aligned"] else "disagrees with your side" if rd["aligned"] is False
                  else "no clear lean either way")]
    L += ["", "This tests the past. A pass is not a promise about the next trade."]
    return "\n".join(L)
