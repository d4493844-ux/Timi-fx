#!/usr/bin/env python3
"""Force ONE setup across a family of symbols with identical plan geometry, and judge the
result against the family-wide significance bar rather than a single-test bar.

Why this exists. A scan that reports whichever setup happens to be live cannot distinguish
an edge from the luckiest cell in a grid. Deriv's volatility indices are one generator at
different volatility scalings, so a setup with a real mechanism should appear across the
siblings. One sibling lighting up while the rest show nothing is what noise looks like.

The bar moves with the size of the grid. Searching k cells and keeping the best needs
roughly z = Phi^-1(1 - 0.05 / (2k)); at 144 cells that is about 3.4, not 2.

    python3 research/analysis_checker/family_test.py BOS 900
    python3 research/analysis_checker/family_test.py FVG 900 R_10 R_25 R_50
    python3 research/analysis_checker/family_test.py BOS 900 --cells 144
"""
import json
import math
import sys
import urllib.error
import urllib.request
from statistics import NormalDist

URL = "https://pedbupgjxlcumidwoktc.supabase.co/functions/v1/timi-analysis"

VOL_FAMILY = ["R_10", "R_25", "R_50", "R_75", "R_100"]


def family_bar(cells: int) -> float:
    """One-sided Bonferroni z for keeping the best of `cells` tests at 0.05 overall.

    One-sided because the only finding we would act on is a setup BEATING random. A setup
    losing to random by a surprising amount is not a tradable discovery, so spending half
    the alpha on that tail would raise the bar for no reason. This matches the family bars
    used elsewhere in TIMI: 150 cells -> 3.40, 300 cells -> 3.59.
    """
    if cells <= 1:
        return 1.645
    return NormalDist().inv_cdf(1.0 - 0.05 / float(cells))


def ask(symbol: str, gran: int, setup: str, timeout: int = 120):
    body = json.dumps({"symbol": symbol, "granularity": gran,
                       "count": 5000, "setup": setup}).encode()
    req = urllib.request.Request(URL, data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r), None
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}"
    except Exception as e:                      # noqa: BLE001 - any transport problem
        return None, type(e).__name__


def main() -> None:
    args = [a for a in sys.argv[1:]]
    # Default to ONE declared test. A 144-cell bar chosen after seeing a promising t is
    # not a bar, it is a threshold moved with the answer in view - the same researcher
    # freedom as retuning a stop after a loss, pointed the safe way. Pass --cells only
    # with a count written down BEFORE the run. For scale: at n=300 a Sharpe-1.6 edge
    # clears 1.96 about 54% of the time and 3.39 about 5% of the time.
    cells = 1
    if "--cells" in args:
        i = args.index("--cells")
        cells = int(args[i + 1])
        del args[i:i + 2]
    setup = args[0] if args else "BOS"
    gran = int(args[1]) if len(args) > 1 and args[1].isdigit() else 900
    syms = args[2:] or VOL_FAMILY

    bar = family_bar(cells)
    print(f"\nsetup {setup}  ·  granularity {gran}s  ·  family bar z={bar:.2f} "
          f"for {cells} cells (one-sided)\n")
    head = (f"{'symbol':<11} {'bar/spd':>8} {'n':>6} {'stopATR':>8} {'edge(R)':>9} "
            f"{'floor(R)':>9} {'t':>6} {'clears':>7}")
    print(head)
    print("-" * len(head))

    rows = []
    for sym in syms:
        d, err = ask(sym, gran, setup)
        if err:
            print(f"{sym:<11} {err}")
            continue
        if d.get("error"):
            print(f"{sym:<11} {str(d['error'])[:60]}")
            continue
        f = d.get("family")
        bs = d.get("bar_spreads")
        bss = f"{bs:.1f}" if isinstance(bs, (int, float)) else "-"
        if not f or not (f.get("measured") or {}).get("enough"):
            n = (f.get("measured") or {}).get("n", 0) if f else 0
            print(f"{sym:<11} {bss:>8} {n:>6}   too few cases of {setup}")
            continue
        t = f.get("edge_t")
        clears = "yes" if isinstance(t, (int, float)) and abs(t) >= bar and t > 0 else "no"
        print(f"{sym:<11} {bss:>8} {f['measured']['n']:>6} {f['stop_atr']:>8.2f} "
              f"{f['edge_R']:>9.3f} {f['floor_R']:>9.3f} {t:>6.2f} {clears:>7}")
        rows.append((sym, f['edge_R'], t, f['measured']['n'],
                     f['floor_R'] / 1.96, bs if isinstance(bs, (int, float)) else 0.0,
                     f['stop_atr']))

    if rows:
        pos = [r for r in rows if r[1] > 0]
        print(f"\n{len(pos)} of {len(rows)} siblings positive; "
              f"{sum(1 for r in rows if r[2] >= bar)} clear the family bar.")
        print("A setup with a real mechanism should appear across the family. One sibling")
        print("alone, with the rest at zero, is the shape of noise and not of an edge.")
        pooled(rows)


def pooled(rows) -> None:
    """Combine the siblings by inverse variance.

    Any one symbol here carries a floor around 0.25R, which is wide enough that a real
    0.1R edge would hide under it. Pooling halves that floor, and halving the floor is
    what turns "we could not see an edge" into "there is no edge above this size". The
    same arithmetic made the gold hour-profile contrast 1.6x sharper.

    Siblings share a wall-clock window, so they are not fully independent and the pooled
    error is a touch optimistic. Mixed signs across the family are the reassurance: had
    one common factor been driving them, they would move together instead.
    """
    def combine(rs, label):
        if len(rs) < 2:
            return
        w = [1.0 / (r[4] * r[4]) for r in rs]
        sw = sum(w)
        edge = sum(wi * r[1] for wi, r in zip(w, rs)) / sw
        se = math.sqrt(1.0 / sw)
        print(f"  {label:<34} {edge:+.3f} R  +/- {se:.3f}   "
              f"floor {1.96 * se:.3f} R   t {edge / se:+.2f}   n={sum(r[3] for r in rs)}")

    print("\npooled across the family, inverse variance weighted:")
    combine(rows, f"all {len(rows)} siblings")
    clean = [r for r in rows if r[5] >= 10.0 and r[6] <= 1.05]
    if clean and len(clean) != len(rows):
        combine(clean, f"{len(clean)} with a structural stop")
    print("  (rows where the spread floor binds measure the cost, not the chart)\n")


if __name__ == "__main__":
    main()
