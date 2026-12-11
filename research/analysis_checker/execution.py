#!/usr/bin/env python3
"""
Event-based execution: one code path for the backtest and for live trading.

A vectorized backtest multiplies a position column by a return column. That is fine for screening an idea and
useless for deciding what will actually happen, because it silently assumes you trade at the price you decided
at, that a stop fills at the stop, and that size is whatever the formula says. All three are false, and all
three flatter the strategy.

So a strategy here never touches prices or arithmetic. It sees a Broker and places orders, and the SAME
strategy object runs against BacktestBroker or a live broker. Anything the backtest refuses, live refuses too,
and for the same reason.

What this models that a vectorized backtest does not:

  NO LOOK-AHEAD      An order placed while tick t is being handled fills at tick t+1. You cannot trade at a
                     price you used to make the decision.
  SPREAD             Buys fill at the ask, sells at the bid. Charged per fill, both ways, every time.
  GAP-THROUGH STOPS  A stop fills at the first price PAST it, not at it. This is the whole story on Boom and
                     Crash: a spike jumps the stop, and the loss is the gap, not the stop distance.
  LOT CONSTRAINTS    Volume minimum and step are enforced, so a size the broker would reject is rejected here.
  RISK LIMITS        The size cap from the risk governor is enforced by the broker, not advised. An order over
                     the cap is refused with a reason.
  MARGIN AND STOP-OUT  Equity, used margin and margin level are tracked, and the position is closed out when
                     the level breaches the stop-out threshold.

    from analysis_checker import execution as ex
    br = ex.BacktestBroker(ex.Instrument("BOOM500", spread_bps=2.0, min_lot=0.2, lot_step=0.01),
                           equity=1452.0, limits=ex.RiskLimits(max_exposure=0.87, session_loss=0.02))
    result = ex.run(br, MyStrategy(), ticks)

`result.net_bps` is one net return per closed trade, which is exactly what risk_sim.py and risk_governor.py
take, so a strategy tested here can be sized by the same tools without reformatting anything.
"""
import os
import sys
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BUY, SELL = 1, -1
MARKET, STOP, LIMIT = "market", "stop", "limit"


# ---------------------------------------------------------------- definitions

@dataclass
class Instrument:
    """Contract terms. Read them from MT5: right-click the symbol, Specification."""
    symbol: str
    spread_bps: float = 2.0          # round-trip spread as a share of price, in basis points
    contract_size: float = 1.0       # units of the index per lot; 1 on Deriv synthetics
    min_lot: float = 0.2
    lot_step: float = 0.01
    max_lot: float = 100.0
    leverage: float = 100.0
    slippage_bps: float = 0.0        # extra adverse price movement on every fill

    def half_spread(self, price: float) -> float:
        return price * self.spread_bps / 2e4

    def ask(self, mid: float) -> float:
        return mid + self.half_spread(mid)

    def bid(self, mid: float) -> float:
        return mid - self.half_spread(mid)

    def fill_price(self, mid: float, side: int) -> float:
        """Price actually paid: the far side of the spread, plus slippage against you."""
        slip = mid * self.slippage_bps / 1e4
        return (self.ask(mid) + slip) if side == BUY else (self.bid(mid) - slip)

    def round_lots(self, lots: float) -> float:
        """Snap to the broker's volume step. Returns 0.0 when the size is below the minimum, because the
        broker would reject it, and a rejected order is not a smaller order. A size or step that is not a
        finite positive number returns 0.0 too, rather than raising deep inside a backtest loop."""
        if not np.isfinite(lots) or not np.isfinite(self.lot_step) or self.lot_step <= 0:
            return 0.0
        if lots < self.min_lot - 1e-12:
            return 0.0
        return float(min(round(lots / self.lot_step) * self.lot_step, self.max_lot))


@dataclass
class RiskLimits:
    """Caps the broker enforces. max_exposure is the governor's size cap, position value per unit of equity."""
    max_exposure: Optional[float] = None
    session_loss: Optional[float] = None       # fraction of session-start equity that halts the session
    session_len: int = 20                      # trades per session
    max_open: int = 1
    stop_out_level: float = 0.5                # close out when equity / used margin falls below this


@dataclass
class Order:
    side: int
    lots: float
    kind: str = MARKET
    price: Optional[float] = None              # trigger for stop and limit orders
    tag: str = ""
    placed_at: int = -1


@dataclass
class Trade:
    side: int
    lots: float
    entry: float
    entry_i: int
    exit: Optional[float] = None
    exit_i: Optional[int] = None
    reason: str = ""
    stop: Optional[float] = None
    target: Optional[float] = None

    @property
    def open(self) -> bool:
        return self.exit is None

    def pnl(self, inst: Instrument) -> float:
        if self.exit is None:
            return 0.0
        return self.side * (self.exit - self.entry) * self.lots * inst.contract_size

    def net_bps(self) -> float:
        """Return on the traded value, which is what the sizing tools expect."""
        if self.exit is None:
            return 0.0
        return self.side * (self.exit - self.entry) / self.entry * 1e4


@dataclass
class Result:
    trades: List[Trade] = field(default_factory=list)
    equity_curve: List[float] = field(default_factory=list)
    rejected: List[str] = field(default_factory=list)
    equity: float = 0.0
    start_equity: float = 0.0
    stopped_out: int = 0
    halted_sessions: int = 0
    rejected_total: int = 0

    @property
    def net_bps(self) -> List[float]:
        return [t.net_bps() for t in self.trades if not t.open]

    @property
    def closed(self) -> List[Trade]:
        return [t for t in self.trades if not t.open]

    def summary(self) -> str:
        n = len(self.closed)
        b = np.array(self.net_bps) if n else np.zeros(0)
        eq = np.array(self.equity_curve) if self.equity_curve else np.array([self.start_equity])
        peak = np.maximum.accumulate(eq)
        dd = float((1 - eq / np.maximum(peak, 1e-12)).max()) if len(eq) else 0.0
        L = [f"EXECUTION RESULT  {n} closed trades",
             f"equity {self.start_equity:,.2f} -> {self.equity:,.2f} ({self.equity / max(self.start_equity, 1e-9):.3f}x), "
             f"worst drawdown {dd * 100:.1f}%"]
        if n:
            L.append(f"average {b.mean():+.2f} bps per trade, win {(b > 0).mean() * 100:.0f}%, "
                     f"worst {b.min():+.1f} bps, best {b.max():+.1f} bps")
        L.append(f"stop-outs {self.stopped_out}, sessions halted on the loss cap {self.halted_sessions}, "
                 f"orders rejected {max(self.rejected_total, len(self.rejected)):,}")
        if self.rejected:
            seen: Dict[str, int] = {}
            for r in self.rejected:
                seen[r.split(":")[0]] = seen.get(r.split(":")[0], 0) + 1
            L.append("  reasons: " + "; ".join(sorted({r for r in self.rejected}))[:400])
            if not self.closed and self.rejected_total:
                L.append("  NOTHING TRADED. Every order was refused, so the equity above is untouched, not a result.")
        return "\n".join(L)


# ---------------------------------------------------------------- broker

class Broker:
    """What a strategy is allowed to do. A live broker implements the same four methods."""

    def buy(self, lots: float, stop: Optional[float] = None, target: Optional[float] = None, tag: str = "") -> bool:
        raise NotImplementedError

    def sell(self, lots: float, stop: Optional[float] = None, target: Optional[float] = None, tag: str = "") -> bool:
        raise NotImplementedError

    def close(self, reason: str = "strategy") -> bool:
        raise NotImplementedError

    @property
    def position(self) -> Optional[Trade]:
        raise NotImplementedError


class BacktestBroker(Broker):
    """Fills on the NEXT tick, charges the spread, gaps stops through, and enforces the risk limits."""

    def __init__(self, inst: Instrument, equity: float, limits: Optional[RiskLimits] = None):
        self.inst = inst
        self.equity = float(equity)
        self.limits = limits or RiskLimits()
        self.res = Result(start_equity=float(equity), equity=float(equity))
        self._pending: List[Order] = []
        self._pos: Optional[Trade] = None
        self._pend_stop: Optional[float] = None
        self._pend_target: Optional[float] = None
        self.i = -1
        self.mid = float("nan")
        self._session_start_equity = float(equity)
        self._halted = False
        self._closed_in_session = 0

    # ------------------------------------------------ strategy-facing

    @property
    def position(self) -> Optional[Trade]:
        return self._pos

    def max_lots(self) -> float:
        """Largest order the limits and the broker's own volume rules allow at the current price."""
        if not np.isfinite(self.mid) or self.limits.max_exposure is None:
            return self.inst.max_lot
        value = self.equity * self.limits.max_exposure
        return self.inst.round_lots(value / (self.mid * self.inst.contract_size))

    def buy(self, lots: float, stop=None, target=None, tag="") -> bool:
        return self._order(BUY, lots, stop, target, tag)

    def sell(self, lots: float, stop=None, target=None, tag="") -> bool:
        return self._order(SELL, lots, stop, target, tag)

    def close(self, reason: str = "strategy") -> bool:
        if self._pos is None:
            return False
        self._pending.append(Order(-self._pos.side, self._pos.lots, MARKET, tag=f"close:{reason}", placed_at=self.i))
        return True

    REJECT_LOG_CAP = 200          # keep the reason, not 80,000 copies of it

    def _reject(self, why: str) -> bool:
        if len(self.res.rejected) < self.REJECT_LOG_CAP:
            self.res.rejected.append(why)
        self.res.rejected_total = getattr(self.res, "rejected_total", 0) + 1
        return False

    def _order(self, side: int, lots: float, stop, target, tag) -> bool:
        if self._halted:
            return self._reject("session halted: loss cap reached")
        if self._pos is not None or any(o.tag != "close" for o in self._pending):
            return self._reject("one position at a time")
        want = self.inst.round_lots(lots)
        if want <= 0:
            return self._reject(f"below broker minimum: {lots:.4f} < {self.inst.min_lot:g} lots")
        cap = self.max_lots()
        if cap <= 0:
            return self._reject(
                f"size cap: the broker minimum of {self.inst.min_lot:g} lots is "
                f"{self.inst.min_lot * self.inst.contract_size * self.mid / max(self.equity, 1e-9):.1f}x equity, "
                f"over the {self.limits.max_exposure:.2f}x cap")
        if want > cap + 1e-12:
            return self._reject(f"size cap: {want:.3f} lots exceeds the {cap:.3f} the "
                                f"{self.limits.max_exposure:.2f}x cap allows")
        self._pending.append(Order(side, want, MARKET, tag=tag, placed_at=self.i))
        self._pend_stop, self._pend_target = stop, target
        return True

    # ------------------------------------------------ engine-facing

    def on_tick(self, i: int, mid: float) -> None:
        """Called by run() BEFORE the strategy sees this tick. Orders from the previous tick fill here, at
        this tick's price, which is what makes look-ahead impossible."""
        self.i, self.mid = i, mid
        self._exits(mid, i)
        self._fills(mid, i)
        self._margin(mid)
        self.res.equity_curve.append(self._equity_now(mid))

    def _fills(self, mid: float, i: int) -> None:
        for o in self._pending:
            if o.tag.startswith("close") or (self._pos is not None and o.side == -self._pos.side):
                if self._pos is not None:
                    self._close_at(self.inst.fill_price(mid, -self._pos.side), i,
                                   o.tag.split(":", 1)[-1] if ":" in o.tag else "strategy")
                continue
            if self._pos is None:
                self._pos = Trade(o.side, o.lots, self.inst.fill_price(mid, o.side), i,
                                  stop=self._pend_stop, target=self._pend_target)
        self._pending.clear()

    def _exits(self, mid: float, i: int) -> None:
        """Stops and targets, checked against this tick's price.

        A stop fills at `mid`, not at the stop level. With one price per tick there is no path inside the
        tick, so a spike that jumps the stop fills wherever the spike landed. That is the real behaviour and
        it is the difference between a 20 bps planned loss and a 150 bps actual one."""
        p = self._pos
        if p is None:
            return
        px = self.inst.fill_price(mid, -p.side)
        if p.stop is not None and ((p.side == BUY and px <= p.stop) or (p.side == SELL and px >= p.stop)):
            self._close_at(px, i, "stop" if abs(px - p.stop) < 1e-12 else "stop gapped")
            return
        if p.target is not None and ((p.side == BUY and px >= p.target) or (p.side == SELL and px <= p.target)):
            self._close_at(px, i, "target")

    def _close_at(self, price: float, i: int, reason: str) -> None:
        p = self._pos
        if p is None:
            return
        p.exit, p.exit_i, p.reason = price, i, reason
        self.equity += p.pnl(self.inst)
        self.res.trades.append(p)
        self._pos = None
        self._closed_in_session += 1
        if self._closed_in_session >= self.limits.session_len:
            self._session_start_equity, self._closed_in_session, self._halted = self.equity, 0, False
        elif self.limits.session_loss is not None and not self._halted and \
                self.equity <= self._session_start_equity * (1 - self.limits.session_loss):
            self._halted = True
            self.res.halted_sessions += 1

    def _margin(self, mid: float) -> None:
        p = self._pos
        if p is None:
            return
        used = p.lots * self.inst.contract_size * mid / self.inst.leverage
        if used > 0 and self._equity_now(mid) / used < self.limits.stop_out_level:
            self._close_at(self.inst.fill_price(mid, -p.side), self.i, "stop-out")
            self.res.stopped_out += 1

    def _equity_now(self, mid: float) -> float:
        p = self._pos
        if p is None:
            return self.equity
        return self.equity + p.side * (self.inst.fill_price(mid, -p.side) - p.entry) * p.lots * self.inst.contract_size

    def finish(self, mid: float) -> Result:
        if self._pos is not None:
            self._close_at(self.inst.fill_price(mid, -self._pos.side), self.i, "end of data")
        self.res.equity = self.equity
        return self.res


# ---------------------------------------------------------------- engine

class Strategy:
    """Subclass and implement on_tick. It gets the broker and the price, and nothing else."""

    def on_tick(self, broker: BacktestBroker, i: int, mid: float) -> None:
        raise NotImplementedError


def run(broker: BacktestBroker, strategy, prices: Sequence[float], progress: Optional[Callable] = None) -> Result:
    """One tick at a time: settle what is outstanding, then let the strategy act on what it can now see."""
    p = np.asarray(prices, float)
    for i, mid in enumerate(p):
        broker.on_tick(i, float(mid))
        if broker.equity <= 0:
            break
        strategy.on_tick(broker, i, float(mid))
        if progress and i % 20000 == 0:
            progress(i, len(p))
    return broker.finish(float(p[min(broker.i + 1, len(p) - 1)]))


class FixedDirection(Strategy):
    """Reference strategy: always take the same side, with a stop and a hold limit. This is the shape of the
    Boom and Crash trade, and it exists so the engine can be checked against a result worked out by hand."""

    def __init__(self, side: int, lots: float, stop_bps: float = 20.0, hold: int = 5, gap: int = 0):
        self.side, self.lots, self.stop_bps, self.hold, self.gap = side, lots, stop_bps, hold, gap
        self._opened_at = -10 ** 9

    def on_tick(self, br: BacktestBroker, i: int, mid: float) -> None:
        pos = br.position
        if pos is not None:
            if i - pos.entry_i >= self.hold:
                br.close("hold expired")
            return
        if i - self._opened_at < self.gap:
            return
        stop = mid * (1 - self.side * self.stop_bps / 1e4)
        if (br.buy if self.side == BUY else br.sell)(self.lots, stop=stop):
            self._opened_at = i


# ---------------------------------------------------------------- CLI

def compare_to_vectorized(res: Result, stop_bps: float, spread_bps: float) -> str:
    """What the naive backtest would have reported on the SAME trades, and what the difference costs.

    The naive version assumes a stop fills at the stop, so it caps every loss at the stop distance plus the
    spread. Clipping the real returns there reproduces its answer exactly, on identical trades, which isolates
    the gap-through assumption from everything else."""
    net = np.array(res.net_bps)
    if not len(net):
        return "No closed trades to compare."
    floor = -(stop_bps + spread_bps)
    naive = np.clip(net, floor, None)
    gapped = [t for t in res.closed if t.reason == "stop gapped"]
    L = [f"AGAINST A VECTORIZED BACKTEST OF THE SAME TRADES",
         f"  event-based, stops gapping through: {net.mean():+.3f} bps per trade",
         f"  naive, stops assumed to fill at the stop: {naive.mean():+.3f} bps per trade",
         f"  the gap-through assumption alone: {naive.mean() - net.mean():+.3f} bps per trade"]
    if gapped:
        w = min(t.net_bps() for t in gapped)
        L += [f"  {len(gapped)} of {len(res.closed)} stops gapped past their level; the worst filled at {w:+.1f} bps "
              f"against a stop that promised {floor:+.1f}"]
    else:
        L.append("  no stop gapped in this sample, so the two agree here. That is a property of this stretch of"
                 " data, not of the strategy.")
    return "\n".join(L)


def main(argv=None) -> None:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("symbol", help="Deriv symbol, e.g. BOOM500, or a path to a tick CSV")
    ap.add_argument("--side", default="sell", choices=["buy", "sell"])
    ap.add_argument("--equity", type=float, default=1000.0)
    ap.add_argument("--lots", type=float, default=None, help="default is the largest the size cap allows")
    ap.add_argument("--spread-bps", type=float, default=2.0, help="round trip; read it from MT5 Market Watch")
    ap.add_argument("--slippage-bps", type=float, default=0.0)
    ap.add_argument("--min-lot", type=float, default=0.2)
    ap.add_argument("--lot-step", type=float, default=0.01)
    ap.add_argument("--leverage", type=float, default=4000.0)
    ap.add_argument("--stop-bps", type=float, default=20.0)
    ap.add_argument("--hold", type=int, default=5, help="ticks held before closing")
    ap.add_argument("--gap", type=int, default=2, help="ticks to wait between trades")
    ap.add_argument("--max-exposure", type=float, default=None, help="size cap from risk_governor.py")
    ap.add_argument("--session-loss", type=float, default=None)
    ap.add_argument("--pages", type=int, default=40)
    a = ap.parse_args(argv)
    if os.path.exists(a.symbol):
        arr = np.loadtxt(a.symbol, delimiter=",", skiprows=1)
        p = arr[:, 1] if arr.ndim > 1 else arr
    else:
        from analysis_checker import tick_scalp as ts
        print(f"loading {a.pages} pages of {a.symbol} ticks ...", flush=True)
        p = ts.load_ticks(a.symbol, a.pages)["p"]
    inst = Instrument(a.symbol, a.spread_bps, 1.0, a.min_lot, a.lot_step, 100.0, a.leverage, a.slippage_bps)
    limits = RiskLimits(max_exposure=a.max_exposure, session_loss=a.session_loss)
    br = BacktestBroker(inst, a.equity, limits)
    lots = a.lots
    if lots is None:
        br.mid = float(p[0])
        allowed = br.max_lots()
        if allowed > 0:
            lots = allowed
            print(f"size: {lots:g} lots" + (f" (the {a.max_exposure:.2f}x cap allows this much)" if a.max_exposure
                                            else " (no cap set, broker maximum)"), flush=True)
        else:
            lots = inst.min_lot
            need = inst.min_lot * inst.contract_size * float(p[0]) / max(a.max_exposure or 1.0, 1e-9)
            print(f"THE CAP ALLOWS NO TRADABLE SIZE. The broker minimum of {inst.min_lot:g} lots at "
                  f"{float(p[0]):,.2f} is {inst.min_lot * float(p[0]) / max(a.equity, 1e-9):.1f}x your equity, "
                  f"over the {a.max_exposure:.2f}x cap.\n"
                  f"  An account of about {need:,.0f} would be needed to place one minimum lot inside the cap.\n"
                  f"  Running anyway at {lots:g} lots so you can see every order refused.", flush=True)
    side = BUY if a.side == "buy" else SELL
    res = run(br, FixedDirection(side, lots, a.stop_bps, a.hold, a.gap), p,
              progress=lambda i, n: print(f"  tick {i:,} of {n:,}", flush=True))
    print()
    print(f"{len(p):,} ticks, {a.side} {lots:g} lots, {a.stop_bps:g} bps stop, {a.hold} tick hold, "
          f"{a.spread_bps:g} bps spread")
    print(res.summary())
    print()
    print(compare_to_vectorized(res, a.stop_bps, a.spread_bps))
    if res.closed:
        print("\nFeed these trades straight into the sizing tools:")
        print("  python3 -c \"from analysis_checker import execution as ex; ...\"  or save res.net_bps to a file")


if __name__ == "__main__":
    main()
