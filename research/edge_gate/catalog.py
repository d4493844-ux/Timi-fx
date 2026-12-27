"""Write EA_CATALOG.md from reports/results.json: one line per idea, in plain words,
with where it died or that it survived. Run after run_all.py."""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
PLAIN = {
    "gold_breakout": "Gold Asian-range breakout: trade the first break of the 00:00-07:00 London range during London morning.",
    "gold_breakout_hmm": "Same gold breakout, but only on days a two-state volatility model (HMM) says calm, or only says wild.",
    "us100_overnight": "US Tech 100 overnight hold: buy at the 16:00 New York close, sell at the 09:30 open.",
    "overnight_reversal": "US Tech 100 overnight reversal: after a down day, hold overnight.",
    "ibs_reversion": "IBS reversion: buy at the close when the day closed near its low (IBS under 0.2), sell next close.",
    "vwap_trend": "VWAP trend: in the US session be long above the day's VWAP and short below it.",
    "liquidity_sweep": "Liquidity sweep: price pokes past yesterday's (or the overnight) high/low and closes back inside; trade back.",
    "rsi2_pullback": "RSI(2) pullback: in an uptrend buy a sharp 1-2 day dip, sell when price is back above its 5-day average.",
    "exhaustion": "Exhaustion: after 3 or 4 lower closes in a row, buy; sell on the first up close.",
}
NOT_RUN = {
    "kalman_pairs": "Kalman pairs: needs two markets that move together. Gold, US Tech 100 and USDJPY are not such a pair, so it was not run.",
    "cubic": "Cubic (batch3a): the photo shows only the name, and there is no public strategy of that name to copy, so it was not run.",
    "cross_fv": "Cross fair value (arch3): same, only the name is known.",
}


def main():
    r = json.load(open(os.path.join(HERE, "reports", "results.json")))
    g2 = {(x["idea"], x["market"]): x for x in r["gate2"]}
    lines = ["# EA catalog", "",
             "Every idea tested, where it stopped, and what it made per trade after Deriv's costs.",
             "bp = basis points, 1 bp = 0.01% of the price. Gate rules: reports/gate_rules.json.", ""]
    seen = []
    for row in r["gate1"]:
        k = (row["idea"], row["market"])
        if k in seen:
            continue
        seen.append(k)
        rows = [x for x in r["gate1"] if (x["idea"], x["market"]) == k]
        best = max(rows, key=lambda x: x["dev"]["t"])
        lines.append(f"## {row['idea']} on {row['market']}")
        lines.append(PLAIN.get(row["idea"], ""))
        if k in g2:
            x = g2[k]
            o = x["oos"]
            best = next(y for y in rows if y["setting"] == x["setting"])
            status = "ALIVE" if x["gate2"] and x.get("gate3") in (True, None) else (
                "KILLED at gate 3 (recent years)" if x["gate2"] else "KILLED at gate 2 (held-back years)")
            lines.append(f"- Status: **{status}**. Setting carried forward: {x['setting']}.")
            lines.append(f"- Development: {best['dev']['n']} trades, {best['dev']['mean']:.1f} bp a trade, t {best['dev']['t']:.2f}.")
            lines.append(f"- Held-back 2015-2020: {o['n']} trades, {o['mean']:.1f} bp a trade, t {o['t']:.2f}, "
                         f"luck check after correction p {x['p_holm']:.3f}, random-trade check p {x['p_random']:.3f}.")
            if x.get("recent"):
                rc = x["recent"]
                lines.append(f"- Recent check (second source, mid-2020 on): {rc['n']} trades, {rc['mean']:.1f} bp a trade, t {rc['t']:.2f}.")
            if x.get("gate2_why"):
                lines.append(f"- Why it died: {'; '.join(x['gate2_why'])}.")
        else:
            lines.append(f"- Status: **KILLED at gate 1** (development years). Best setting {best['setting']}: "
                         f"{best['dev']['n']} trades, {best['dev']['mean']:.1f} bp a trade, t {best['dev']['t']:.2f}.")
            lines.append(f"- Why: {'; '.join(best['gate1_why'])}.")
        lines.append("")
    lines.append("## Not run")
    for v in NOT_RUN.values():
        lines.append(f"- {v}")
    open(os.path.join(HERE, "EA_CATALOG.md"), "w").write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
