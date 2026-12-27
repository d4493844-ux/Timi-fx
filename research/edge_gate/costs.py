"""What a trade costs on Deriv MT5. Change these numbers to your own Ctrl+U readings.

Spread is charged once per round trip (you buy at the ask and sell at the bid).
Swap is charged for every night a trade is open at Deriv's rollover (taken here as 17:00 New York),
three nights on Wednesday for gold and FX, three nights on Friday for US Tech 100.

Sources (read Dec 26 2026):
  gold:  deriv.com gold page - 16 points spread on the MT5 Standard account, 36 points on Swap-free.
  US Tech 100: deriv.com US Tech 100 page - "spreads from $0.90" (a floor, not the typical spread).
  USDJPY: 1.2 pips, from earlier TIMI notes.
Deriv does not publish swap rates on these pages, so swap is modelled as a yearly rate on the position size.
"""

# spread as basis points of price (1 bp = 0.01%). Set a little wider than Deriv's floor.
SPREAD_BP = {
    "XAUUSD": 1.0,   # about $0.30-0.40 at today's gold price, wider than the quoted 16 points
    "US100": 0.75,   # about 1.5-2 index points, wider than the quoted 0.90 floor
    "USDJPY": 1.0,   # about 1.5 pips at 150
}
# Swap-free account: wider spread, no swap (gold only is quoted: 36 vs 16 points, so 2.25x)
SWAPFREE_SPREAD_MULT = 2.25

# swap per year as a fraction of position size, (long, short); a positive number is a cost
SWAP_YEARLY = {
    "XAUUSD": (0.05, 0.05),
    "US100": (0.06, 0.06),
    "USDJPY": (0.02, 0.06),
}
TRIPLE_DAY = {"XAUUSD": 2, "USDJPY": 2, "US100": 4}   # Monday=0 ... Wednesday=2, Friday=4


def swap_bp_per_night(sym, side):
    lng, sht = SWAP_YEARLY[sym]
    rate = lng if side > 0 else sht
    return rate / 360.0 * 1e4


def net_bp(sym, gross_bp, side, nights, spread_mult=1.0, swapfree=False):
    """gross_bp, side, nights are arrays. Returns net basis points per trade."""
    import numpy as np
    side = np.asarray(side)
    nights = np.asarray(nights, dtype=float)
    if swapfree:
        sp = SPREAD_BP[sym] * SWAPFREE_SPREAD_MULT * spread_mult
        return np.asarray(gross_bp) - sp
    sp = SPREAD_BP[sym] * spread_mult
    lng, sht = SWAP_YEARLY[sym]
    sw = np.where(side > 0, lng, sht) / 360.0 * 1e4 * nights
    return np.asarray(gross_bp) - sp - sw
