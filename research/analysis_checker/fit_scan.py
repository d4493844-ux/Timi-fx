#!/usr/bin/env python3
"""
Which symbols can this account actually trade, and what happens when it does.

Two questions at once, because the answers interact:

  DOES IT FIT    An order needs min_lot x contract_size x price of position value. The risk governor caps
                 position value at `cap` x equity. A symbol is tradable only when the broker's smallest legal
                 order is already inside that cap. For a small account this rules out most symbols, and it has
                 nothing to do with the strategy.

  WHAT HAPPENS   For the symbols that fit, the event-based engine runs a fixed-direction trade through the real
                 execution path: fills on the next tick, spread charged both ways, stops gapping through.

The volatility indices are generated as a random walk with a fixed volatility, so a fixed-direction trade on
one has an expected return of EXACTLY ZERO before costs, and minus the spread after. The report prints that
theoretical number next to the measured one. They should agree. If a measured result beats theory by much more
than its own error bar, the first suspect is a bug in the harness, not an edge.

    python3 research/analysis_checker/fit_scan.py --equity 20 --cap 0.87
    python3 research/analysis_checker/fit_scan.py --equity 2000 --cap 0.87 --backtest --pages 20

MIN LOTS ARE NOT AUTHORITATIVE HERE. Deriv's published figures differ between its regional sites and change
over time. Check each symbol in MT5 (right-click, Specification, "Volume min") and pass --lots-file with a
`symbol,min_lot` line per symbol, or correct MIN_LOT below.
"""
import argparse
import os
import sys
from typing import Dict, List, Optional, Sequence

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_checker import execution as ex  # noqa: E402

# Starting points only, from Deriv's published tables. VERIFY EACH IN MT5 BEFORE RELYING ON IT.
MIN_LOT = {
    "R_10": 0.3, "R_25": 0.3, "R_50": 4.0, "R_75": 0.01, "R_100": 0.2,
    "1HZ10V": 0.1, "1HZ25V": 0.01, "1HZ50V": 0.01, "1HZ75V": 0.01, "1HZ100V": 0.01,
    "JD10": 0.01, "JD25": 0.01, "JD50": 0.01, "JD75": 0.01, "JD100": 0.01,
    "BOOM300N": 1.0, "BOOM500": 0.2, "BOOM1000": 0.1,
    "CRASH300N": 1.0, "CRASH500": 0.2, "CRASH1000": 0.1,
    "STPRNG": 0.1,
}
MIN_LOT = {k.upper(): v for k, v in MIN_LOT.items()}      # lookups uppercase, so the table must too
VOLATILITY = ["R_10", "R_25", "R_50", "R_75", "R_100", "1HZ10V", "1HZ25V", "1HZ50V", "1HZ75V", "1HZ100V"]
DEFAULT_SYMBOLS = VOLATILITY + ["JD25", "JD75", "BOOM500", "CRASH500", "stpRNG"]


def load_lots(path: Optional[str]) -> Dict[str, float]:
    """A `symbol,min_lot` file exported or typed from MT5 overrides the built-in guesses."""
    out = dict(MIN_LOT)
    if not path:
        return out
    with open(path) as f:
        for ln in f:
            parts = [x.strip() for x in ln.replace("\t", ",").split(",") if x.strip()]
            if len(parts) >= 2:
                try:
                    out[parts[0].upper()] = float(parts[1])
                except ValueError:
                    continue
    return out


def fits(equity: float, cap: float, price: float, min_lot: float, contract_size: float = 1.0) -> Dict:
    value = min_lot * contract_size * price
    budget = equity * cap
    return {"price": price, "min_lot": min_lot, "min_value": value, "budget": budget,
            "fits": value <= budget + 1e-9, "needed_equity": value / cap if cap > 0 else float("inf"),
            "forced_exposure": value / equity if equity > 0 else float("inf")}


def theory_bps(spread_bps: float) -> float:
    """Expected net return per trade of a fixed-direction trade on a driftless random walk: minus the spread.

    The volatility indices are built as a random walk, so the expected price change over any holding period is
    zero whichever side you take. Nothing is left but the cost of getting in and out."""
    return -spread_bps


def backtest_symbol(prices: Sequence[float], spread_bps: float, lots: float, min_lot: float, stop_bps: float,
                    hold: int, gap: int, side: int, equity: float, cap: Optional[float],
                    leverage: float = 4000.0) -> Dict:
    inst = ex.Instrument("X", spread_bps, 1.0, min_lot, 0.01, 1e6, leverage)
    br = ex.BacktestBroker(inst, equity, ex.RiskLimits(max_exposure=cap))
    res = ex.run(br, ex.FixedDirection(side, lots, stop_bps, hold, gap), prices)
    net = np.array(res.net_bps)
    if not len(net):
        return {"trades": 0, "note": (res.rejected[0] if res.rejected else "no trades")}
    se = float(net.std(ddof=1) / np.sqrt(len(net))) if len(net) > 1 else float("nan")
    gapped = [t.net_bps() for t in res.closed if t.reason == "stop gapped"]
    return {"trades": len(net), "mean_bps": float(net.mean()), "se_bps": se, "win": float((net > 0).mean()),
            "worst_bps": float(net.min()), "best_bps": float(net.max()),
            "gapped": len(gapped), "worst_gap_bps": float(min(gapped)) if gapped else float("nan"),
            "end_equity": res.equity, "start_equity": res.start_equity, "stopped_out": res.stopped_out}


def scan(symbols: Sequence[str], equity: float, cap: float, lots_table: Dict[str, float], pages: int = 2,
         spread_bps: float = 2.0, do_backtest: bool = False, stop_bps: float = 20.0, hold: int = 5,
         gap: int = 2, side: int = ex.SELL, loader=None) -> List[Dict]:
    from analysis_checker import tick_scalp as ts
    loader = loader or (lambda s, p: ts.load_ticks(s, p)["p"])
    rows = []
    for sym in symbols:
        lot = lots_table.get(sym.upper(), float("nan"))
        row: Dict = {"symbol": sym, "min_lot": lot}
        if not np.isfinite(lot) or lot <= 0:
            row["error"] = "no minimum lot known: add it with --lots-file (MT5, Specification, Volume min)"
            rows.append(row)
            continue
        try:
            print(f"{sym}: loading ticks ...", flush=True)
            p = np.asarray(loader(sym, pages), float)
        except Exception as e:
            row["error"] = str(e)[:70]
            rows.append(row)
            continue
        row.update(fits(equity, cap, float(p[-1]), row["min_lot"]))
        if do_backtest:
            size = max(float(row["min_lot"]), 0.01)
            row["bt"] = backtest_symbol(p, spread_bps, size, row["min_lot"], stop_bps, hold, gap,
                                        side, max(equity, row["needed_equity"]), None)
            row["bt_unconstrained_equity"] = max(equity, row["needed_equity"])
        rows.append(row)
    return rows


def format_scan(rows: List[Dict], equity: float, cap: float, spread_bps: float, stop_bps: float, hold: int,
                side: int) -> str:
    L = [f"FIT SCAN   equity {equity:,.2f}, size cap {cap:.2f}x, so at most {equity * cap:,.2f} of position value",
         "", "symbol      price       min lot  smallest order  fits?  account needed"]
    for r in rows:
        if "error" in r:
            L.append(f"{r['symbol']:<11} {r['error']}")
            continue
        L.append(f"{r['symbol']:<11} {r['price']:>10,.2f}  {r['min_lot']:>7.2f}  {r['min_value']:>14,.2f}  "
                 f"{'YES' if r['fits'] else ' no':>5}  {r['needed_equity']:>14,.0f}")
    ok = [r for r in rows if r.get("fits")]
    L += ["", f"{len(ok)} of {len([r for r in rows if 'error' not in r])} symbols fit this account"
              + (": " + ", ".join(r["symbol"] for r in ok) if ok else "."),
          "Min lots here are Deriv's published figures and they differ between sites. Verify each one in MT5",
          "(right-click the symbol, Specification, 'Volume min') and pass --lots-file to correct them."]
    if any("bt" in r for r in rows):
        th = theory_bps(spread_bps)
        L += ["", f"BACKTEST  {'sell' if side == ex.SELL else 'buy'}, {stop_bps:g} bps stop, {hold} tick hold, "
                  f"{spread_bps:g} bps spread, real execution path",
              f"Theory for a random walk: {th:+.2f} bps per trade (zero expected move, minus the spread).",
              "", "symbol      trades   mean bps   std err   theory   win%   worst   stops gapped"]
        for r in rows:
            b = r.get("bt")
            if not b:
                continue
            if not b["trades"]:
                L.append(f"{r['symbol']:<11} {b.get('note', 'no trades')}")
                continue
            flag = ""
            if np.isfinite(b["se_bps"]) and b["se_bps"] > 0:
                z = (b["mean_bps"] - th) / b["se_bps"]
                flag = "  <- beats theory, check for a bug" if z > 3 else ("  <- below theory" if z < -3 else "")
            L.append(f"{r['symbol']:<11} {b['trades']:>6,}  {b['mean_bps']:>+9.3f}  {b['se_bps']:>8.3f}  "
                     f"{th:>+7.2f}  {b['win'] * 100:>4.0f}  {b['worst_bps']:>+7.1f}  {b['gapped']:>6}{flag}")
        L += ["", "Where a symbol did not fit, the backtest was run on an account large enough to place one",
              "minimum lot, so the strategy is measured rather than refused. That is a hypothetical account.",
              "", "A result within a few standard errors of theory means the engine is behaving and the symbol has",
              "no edge, which is what a random walk minus a spread looks like. These indices are generated by a",
              "cryptographically secure random number generator, so there is nothing in them to find; the point",
              "of running it is to confirm the harness agrees with the arithmetic."]
    return "\n".join(L)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    ap.add_argument("--equity", type=float, default=20.0)
    ap.add_argument("--cap", type=float, default=0.87, help="size cap from risk_governor.py")
    ap.add_argument("--lots-file", default=None, help="a symbol,min_lot file taken from MT5 Specification")
    ap.add_argument("--pages", type=int, default=2, help="pages of ticks; more for the backtest")
    ap.add_argument("--spread-bps", type=float, default=2.0)
    ap.add_argument("--backtest", action="store_true")
    ap.add_argument("--stop-bps", type=float, default=20.0)
    ap.add_argument("--hold", type=int, default=5)
    ap.add_argument("--gap", type=int, default=2)
    ap.add_argument("--side", default="sell", choices=["buy", "sell"])
    a = ap.parse_args(argv)
    side = ex.SELL if a.side == "sell" else ex.BUY
    rows = scan([s.strip() for s in a.symbols.split(",") if s.strip()], a.equity, a.cap,
                load_lots(a.lots_file), a.pages, a.spread_bps, a.backtest, a.stop_bps, a.hold, a.gap, side)
    print()
    print(format_scan(rows, a.equity, a.cap, a.spread_bps, a.stop_bps, a.hold, side))


if __name__ == "__main__":
    main()
