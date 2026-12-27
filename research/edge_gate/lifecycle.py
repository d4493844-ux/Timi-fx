"""Prop-firm lifecycle model, the same idea as the 'lifecycle challenge vs funded' heatmap.

For a trade list it asks: if you risk X% a trade during the challenge and Y% once funded,
how often do you pass, and what is the whole cycle worth on average after the fee?

Default rules are a typical 2-phase-free, one-step challenge; change them to your firm's:
  target +8%, account lost at -10% from the start, lost at -5% in one day, 60 trading days max.
  Funded: 60 trading days, you keep 80% of profit at the end, account lost at -10%.
  Fee: 1% of account size.
Only useful if you trade prop challenges. On your own Deriv account the same code tells you
which risk per trade gives the best growth for the drawdown you can live with.
"""
import numpy as np

RULES = dict(target=0.08, max_loss=0.10, daily_loss=0.05, days=60, funded_days=60,
             split=0.80, fee=0.01)


def _sim(r_trades, per_day, risk, days, target, max_loss, daily_loss, rng):
    """r_trades: trade results in units of one typical trade (net / sd). Returns final pnl or
    'pass'/'fail' flags."""
    eq = 1.0
    for _ in range(days):
        k = rng.poisson(per_day)
        day0 = eq
        for _ in range(k):
            eq *= 1 + risk * rng.choice(r_trades)
            if eq <= 1 - max_loss or eq <= day0 * (1 - daily_loss):
                return "fail", eq - 1
            if target is not None and eq >= 1 + target:
                return "pass", eq - 1
    return ("timeout" if target is not None else "end"), eq - 1


def grid(net_bp, trades_per_year, risks=(0.0025, 0.005, 0.0075, 0.01, 0.015, 0.02),
         sims=3000, seed=11, rules=RULES):
    x = np.asarray(net_bp, dtype=float)
    r = x / x.std()
    per_day = trades_per_year / 252.0
    rng = np.random.default_rng(seed)
    out = {}
    for rc in risks:
        res = [_sim(r, per_day, rc, rules["days"], rules["target"], rules["max_loss"], rules["daily_loss"], rng)
               for _ in range(sims)]
        pass_rate = np.mean([s == "pass" for s, _ in res])
        for rf in risks:
            fund = [_sim(r, per_day, rf, rules["funded_days"], None, rules["max_loss"], rules["daily_loss"], rng)[1]
                    for _ in range(max(300, sims // 5))]
            payout = np.mean([max(p, 0) * rules["split"] for p in fund])
            out[(rc, rf)] = dict(pass_rate=float(pass_rate), funded_payout=float(payout),
                                 ev=float(pass_rate * payout - rules["fee"]))
    return out


def as_text(g):
    risks = sorted({k[0] for k in g})
    lines = ["Expected value of one full cycle, % of account (rows: challenge risk, columns: funded risk)",
             "challenge\\funded " + " ".join(f"{r*100:5.2f}%" for r in risks)]
    for rc in risks:
        lines.append(f"{rc*100:5.2f}% (pass {g[(rc, risks[0])]['pass_rate']*100:4.1f}%) " +
                     " ".join(f"{g[(rc, rf)]['ev']*100:6.2f}" for rf in risks))
    return "\n".join(lines)
