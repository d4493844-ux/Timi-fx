#!/usr/bin/env python3
"""
Is the PAYOUT mispriced? A question with no forecasting in it.

Every test so far asked whether the next price move can be predicted. On the volatility indices the answer is
measured and it is no. This asks something different: Deriv publishes the volatility of each index, which fixes
the true probability of every contract outcome by arithmetic. Compare that probability against the payout they
quote and the house edge falls out exactly. No model, no fitting, no prediction.

    fair payout for a probability p  =  1 / p
    house edge                       =  1 - p x (quoted payout multiple)

One result worth knowing before looking at any quote. Deriv builds these as a price martingale: the expected
PRICE is unchanged, which is what our 85,547-trade measurement confirmed. But for a log-normal process a
flat mean means the MEDIAN falls, so

    P(price ends higher) = Phi(-sigma x sqrt(T) / 2)  <  0.5

A Rise contract is therefore structurally worse than a Fall contract on the same index, before any house
edge, and the gap grows with volatility and duration. On Volatility 100 over one day it is about 49% against
51%. Over ten seconds it is 49.99%, which is nothing. Whether Deriv's quoted payouts reflect that asymmetry is
the first thing to check, and it is checkable.

    python3 research/analysis_checker/payoff.py table
    python3 research/analysis_checker/payoff.py edge --prob 0.4896 --payout 1.95
    python3 research/analysis_checker/payoff.py quote --symbol R_100 --duration 300 --stake 1
"""
import argparse
import math
import os
import sys
from typing import Dict, List, Optional, Sequence

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

YEAR_SECONDS = 365.0 * 24 * 3600          # Deriv's indices run continuously, so a calendar year
# Published annualised volatility of each index, from Deriv's own descriptions.
VOL = {"R_10": 0.10, "R_25": 0.25, "R_50": 0.50, "R_75": 0.75, "R_100": 1.00,
       "1HZ10V": 0.10, "1HZ25V": 0.25, "1HZ50V": 0.50, "1HZ75V": 0.75, "1HZ100V": 1.00,
       "1HZ150V": 1.50, "1HZ250V": 2.50}


def norm_cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


def sigma_sqrt_t(vol_annual: float, duration_sec: float) -> float:
    return vol_annual * math.sqrt(max(duration_sec, 0.0) / YEAR_SECONDS)


# ---------------------------------------------------------------- true probabilities

def prob_higher(vol_annual: float, duration_sec: float, barrier_rel: float = 0.0) -> float:
    """P(price at expiry is above the barrier), barrier given as a fractional offset from spot.

    Under a driftless price the log price drifts at -sigma^2/2, so a Rise contract (barrier_rel = 0) sits
    just below a half. That is not an edge for the seller to exploit, it is the log-normal median effect, and
    it is the reason Rise and Fall are not symmetric."""
    s = sigma_sqrt_t(vol_annual, duration_sec)
    if s <= 0:
        return 0.5 if barrier_rel == 0 else (1.0 if barrier_rel < 0 else 0.0)
    return norm_cdf((-math.log1p(barrier_rel) - 0.5 * s * s) / s)


def prob_rise(vol_annual: float, duration_sec: float) -> float:
    return prob_higher(vol_annual, duration_sec, 0.0)


def prob_touch(vol_annual: float, duration_sec: float, barrier_rel: float) -> float:
    """P(price touches a single barrier at any time before expiry). Reflection principle on the log price,
    using the driftless approximation, which is tight for the short durations these contracts use."""
    s = sigma_sqrt_t(vol_annual, duration_sec)
    b = abs(math.log1p(barrier_rel))
    if s <= 0:
        return 0.0 if b > 0 else 1.0
    return min(2.0 * norm_cdf(-b / s), 1.0)


def prob_stays_between(vol_annual: float, duration_sec: float, barrier_rel: float, terms: int = 40) -> float:
    """P(price stays inside +/- barrier_rel for the whole duration). Series solution for a driftless walk
    between two absorbing barriers."""
    s = sigma_sqrt_t(vol_annual, duration_sec)
    b = abs(math.log1p(barrier_rel))
    if s <= 0:
        return 1.0
    total = 0.0
    for k in range(-terms, terms + 1):
        total += (-1) ** k * (norm_cdf(((2 * k + 1) * b) / s) - norm_cdf(((2 * k - 1) * b) / s))
    return min(max(total, 0.0), 1.0)


# ---------------------------------------------------------------- the edge

def fair_payout(prob: float) -> float:
    """Payout multiple on the stake that makes the bet break even."""
    return float("inf") if prob <= 0 else 1.0 / prob


def house_edge(prob: float, payout_multiple: float) -> float:
    """Share of the stake the house keeps per bet. Negative means the bet favours you."""
    return 1.0 - prob * payout_multiple


def assess(prob: float, payout_multiple: float, name: str = "") -> Dict:
    e = house_edge(prob, payout_multiple)
    return {"name": name, "prob": prob, "payout": payout_multiple, "fair_payout": fair_payout(prob),
            "house_edge": e, "expectancy_per_stake": -e,
            "verdict": "MISPRICED IN YOUR FAVOUR" if e < -1e-9 else ("fair" if abs(e) <= 1e-9 else "house edge")}


# ---------------------------------------------------------------- reports

def rise_fall_table(durations: Sequence[float] = (10, 60, 300, 3600, 86400),
                    symbols: Sequence[str] = ("R_10", "R_50", "R_100", "1HZ250V")) -> str:
    L = ["RISE VERSUS FALL: the built-in asymmetry, before any house edge",
         "", "P(rise) = Phi(-sigma sqrt(T) / 2). A flat expected price means a falling median, so Rise is",
         "structurally the worse side. The gap is what a correctly priced pair of payouts would reflect.",
         "", "symbol     duration     P(rise)    P(fall)   fair Rise payout   fair Fall payout   gap"]
    for sym in symbols:
        v = VOL.get(sym)
        if v is None:
            continue
        for d in durations:
            p = prob_rise(v, d)
            lbl = f"{d:.0f}s" if d < 3600 else (f"{d / 3600:.0f}h" if d < 86400 else f"{d / 86400:.0f}d")
            L.append(f"{sym:<10} {lbl:>8}   {p * 100:>8.4f}%  {(1 - p) * 100:>7.4f}%   "
                     f"{fair_payout(p):>16.5f}   {fair_payout(1 - p):>16.5f}   {(1 - 2 * p) * 100:>5.2f}%")
    L += ["", "'gap' is how much more likely Fall is than Rise, in percentage points. Below a minute it is",
          "negligible and both sides are a coin flip. Over hours and days it is real, and a broker quoting one",
          "payout for both sides is charging the Rise buyer twice: once for the house edge and once for this."]
    return "\n".join(L)


def format_assess(rows: List[Dict]) -> str:
    L = ["CONTRACT PRICING", "", "contract                     true prob   quoted payout   fair payout   house edge   per-stake expectancy"]
    for r in rows:
        L.append(f"{r['name']:<28} {r['prob'] * 100:>8.3f}%   {r['payout']:>13.4f}   {r['fair_payout']:>11.4f}   "
                 f"{r['house_edge'] * 100:>9.2f}%   {r['expectancy_per_stake'] * 100:>+9.2f}%")
    bad = [r for r in rows if r["house_edge"] < 0]
    L.append("")
    if bad:
        L += ["MISPRICED IN YOUR FAVOUR:"] + [f"  {r['name']}: {-r['house_edge'] * 100:+.2f}% per stake" for r in bad]
        L += ["", "Check this before trusting it: the published volatility must be right, the duration must match",
              "what the contract actually measures, and the payout must be the one you would really be filled at.",
              "A mispricing this visible is more often a wrong input than a free lunch."]
    else:
        L += ["No contract here is priced in your favour. The house edge is the expected loss per stake, and it",
              "applies to every bet regardless of direction, duration or how the entry is timed."]
    return "\n".join(L)


# ---------------------------------------------------------------- live quotes

def fetch_quote(symbol: str, duration_sec: int, stake: float = 1.0, contract_type: str = "CALL",
                currency: str = "USD", timeout: int = 20) -> Dict:
    """Deriv's own quoted payout for a contract, from the public proposal endpoint.

    CALL is Rise, PUT is Fall. Returns the payout multiple on the stake, which is what `assess` needs."""
    import asyncio
    import json
    try:
        import websockets
    except ImportError:
        raise SystemExit("pip install --user websockets")

    async def go() -> Dict:
        from analysis_checker import deriv_history as dh
        url = getattr(dh, "WS_URL", None) or os.environ.get(
            "TIMI_DERIV_URL", "wss://api.derivws.com/trading/v1/options/ws/public")
        async with websockets.connect(url, open_timeout=timeout, close_timeout=5) as ws:
            # The newer gateway takes `underlying_symbol` and rejects `symbol`; the legacy one is the
            # other way round. Try each rather than guessing which gateway answered.
            base = {"proposal": 1, "amount": stake, "basis": "stake", "contract_type": contract_type,
                    "currency": currency, "duration": duration_sec, "duration_unit": "s"}
            last = "no proposal came back"
            for field in ("underlying_symbol", "symbol"):
                await ws.send(json.dumps({**base, field: symbol}))
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=timeout))
                if msg.get("error"):
                    last = msg["error"].get("message", "proposal refused")
                    continue
                p = msg.get("proposal")
                if p:
                    payout = float(p.get("payout", 0.0))
                    ask = float(p.get("ask_price", stake))
                    return {"payout": payout, "ask_price": ask,
                            "payout_multiple": payout / ask if ask > 0 else float("nan"),
                            "spot": p.get("spot"), "display": p.get("longcode", "")[:120]}
            raise RuntimeError(f"{last}. Get the real code from symbols.py and pass it to --symbol.")

    return asyncio.run(go())


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("table", help="the Rise/Fall asymmetry across symbols and durations")
    e = sub.add_parser("edge", help="house edge from a probability and a payout")
    e.add_argument("--prob", type=float, required=True)
    e.add_argument("--payout", type=float, required=True, help="payout multiple on the stake")
    q = sub.add_parser("quote", help="fetch Deriv's quoted payout and compare it with the true probability")
    q.add_argument("--symbol", default="R_100")
    q.add_argument("--duration", type=int, default=300, help="seconds")
    q.add_argument("--stake", type=float, default=1.0)
    q.add_argument("--vol", type=float, default=None, help="override the published volatility")
    a = ap.parse_args(argv)

    if a.cmd == "table":
        print(rise_fall_table())
    elif a.cmd == "edge":
        print(format_assess([assess(a.prob, a.payout, f"p={a.prob:.4f} at {a.payout:.4f}x")]))
    else:
        vol = a.vol if a.vol is not None else VOL.get(a.symbol)
        if vol is None:
            raise SystemExit(f"no published volatility for {a.symbol}; pass --vol")
        rows = []
        for ctype, label, prob in (("CALL", "Rise", prob_rise(vol, a.duration)),
                                   ("PUT", "Fall", 1.0 - prob_rise(vol, a.duration))):
            try:
                qt = fetch_quote(a.symbol, a.duration, a.stake, ctype)
            except Exception as exc:
                print(f"{label}: quote failed ({str(exc)[:90]})")
                continue
            rows.append(assess(prob, qt["payout_multiple"], f"{a.symbol} {label} {a.duration}s"))
        if rows:
            print(format_assess(rows))
            print(f"\nVolatility used: {vol * 100:.0f}% a year, as published. If that figure is wrong every"
                  f"\nnumber above is wrong, so confirm it before acting on any of this.")


if __name__ == "__main__":
    main()
