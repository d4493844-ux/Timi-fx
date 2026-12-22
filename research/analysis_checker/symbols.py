#!/usr/bin/env python3
"""
What can this account actually trade? The real symbol codes, from Deriv.

Every guess I made at a symbol code was wrong, and a wrong code just fails validation, so nothing gets
measured. This asks Deriv for the authoritative list and groups it so the structured families are obvious.

    python3 research/analysis_checker/symbols.py                       # everything, grouped
    python3 research/analysis_checker/symbols.py --structured          # only the families worth auditing
    python3 research/analysis_checker/symbols.py --grep drift
    python3 research/analysis_checker/symbols.py --save               # write data/symbols.csv

The structured families are the ones Deriv describes as having drift, bias, asymmetric steps, resets or
boundary events. Those are the ones the structure audit is for. The volatility, jump, boom, crash and step
families are already measured and closed.
"""
import argparse
import asyncio
import csv
import json
import os
import re
import sys
from typing import Dict, List, Optional, Sequence

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
DEFAULT_URL = "wss://api.derivws.com/trading/v1/options/ws/public"

# Families whose drift is NOT established, keyed by what to look for in the display name.
STRUCTURED_SUBMARKETS = {
    "range_index": "Range Break: bounded, with breaks at a stated rate",
    "step_index": "Step family: fixed-size steps; only stpRNG itself has been measured",
}
STRUCTURED = {
    "drift": "Drift Switching: regimes with a stated drift",
    "trek": "Trek: a stated directional bias",
    "skew": "Skew Step: asymmetric step probabilities",
    "dex": "DEX: spikes and drops at stated intervals",
    "range break": "Range Break: boundary events",
    "daily reset": "Daily Reset: resets each day",
    "hybrid": "Hybrid: real-market behaviour mixed in",
    "volatility switch": "Volatility Switch: the volatility level itself changes",
}
# Families already measured at zero gross drift across 85,547 trades, matched on the SYMBOL CODE and
# anchored. Display-name matching was wrong a third time here: "step index" sits inside "Multi Step Index",
# so a family that has never been tested was being reported as closed. Closing an untested family is the
# expensive direction for that mistake, because it is the ones left open that are worth the work.
CLOSED_CODES = (r"R_\d+", r"1HZ\d+V", r"BOOM\d+N?", r"CRASH\d+N?", r"JD\d+", r"stpRNG")


def fetch(url: Optional[str] = None, timeout: int = 25, verbose: bool = True) -> List[Dict]:
    """The active_symbols call, tried in every shape across every gateway.

    `product_type` is rejected outright by the newer options gateway, and the old code sent it
    unconditionally, so a field Deriv does not want looked exactly like "no symbols exist"."""
    from analysis_checker.contract_scan import GATEWAYS, try_api
    urls = [url] if url else ([os.environ["TIMI_DERIV_URL"]] if os.environ.get("TIMI_DERIV_URL") else GATEWAYS)
    variants = [{"active_symbols": "full"},
                {"active_symbols": "brief"},
                {"active_symbols": "full", "product_type": "basic"},
                {"active_symbols": "brief", "product_type": "basic"}]
    msg, tried = try_api(variants, urls, verbose)
    if msg is None:
        raise RuntimeError("no gateway returned a symbol list. What each one said:\n" + "\n".join(tried))
    rows = msg.get("active_symbols")
    if rows is None:
        for key in ("symbols", "underlyings", "data"):
            if isinstance(msg.get(key), list):
                rows = msg[key]
                break
    if rows is None:
        raise RuntimeError("a gateway replied but carried no symbol list, so the response shape changed "
                           f"rather than the request being wrong. Keys: {sorted(msg)}\n" + "\n".join(tried))
    return rows


def fetch_all(verbose: bool = True) -> Dict[str, object]:
    """Every gateway separately, so "my account does not have it" can be told apart from "this endpoint
    does not serve it". The options gateway answers first and may list a narrower universe than the
    general v3 gateways, which is invisible when the first success short-circuits the search."""
    from analysis_checker.contract_scan import GATEWAYS
    out: Dict[str, object] = {}
    for url in GATEWAYS:
        host = url.split("//")[-1].split("/")[0]
        try:
            out[host] = fetch(url=url, verbose=False)
        except Exception as e:
            out[host] = RuntimeError(str(e)[:140])
        if verbose:
            got = out[host]
            print(f"  {host}: " + (f"{len(got)} symbols" if isinstance(got, list) else f"failed, {got}"),
                  flush=True)
    return out


def compare_gateways(per_host: Dict[str, object], pattern: Optional[str] = None) -> str:
    """What each gateway serves, and whether a pattern appears anywhere on any of them."""
    L = ["GATEWAY COMPARISON"]
    union: Dict[str, str] = {}
    for host, got in per_host.items():
        if not isinstance(got, list):
            L.append(f"  {host}: failed, {got}")
            continue
        rows = normalise(got)
        subs = sorted({r["submarket"] for r in rows if r["submarket"]})
        for r in rows:
            union[r["symbol"]] = r["display"]
        L.append(f"  {host}: {len(rows)} symbols, {len(subs)} submarkets")
        for sm in subs:
            n = sum(1 for r in rows if r["submarket"] == sm)
            L.append(f"      {sm} ({n})")
    L.append(f"  union across gateways: {len(union)} distinct symbols")
    if pattern:
        hits = [(c, d) for c, d in sorted(union.items()) if re.search(pattern, f"{c} {d}", re.I)]
        # union carries code and display only; submarkets were listed above and are searched there.
        L.append("")
        if hits:
            L.append(f"'{pattern}' matched {len(hits)} symbol(s) across all gateways:")
            L += [f"    {c:<16} {d}" for c, d in hits]
        else:
            L.append(f"'{pattern}' matched NOTHING on any gateway, across {len(union)} distinct symbols.")
            L.append("That is the account's real universe, not an endpoint quirk. A family absent here")
            L.append("cannot be traded or tested, whatever the product pages say.")
    return "\n".join(L)


def normalise(raw: Sequence[Dict]) -> List[Dict]:
    """Keeps only what matters, under stable names, whichever gateway answered."""
    out = []
    for s in raw:
        code = s.get("symbol") or s.get("underlying_symbol") or ""
        if not code:
            continue
        out.append({"symbol": code,
                    "display": s.get("display_name") or s.get("name") or code,
                    "market": s.get("market_display_name") or s.get("market") or "",
                    "submarket": s.get("submarket_display_name") or s.get("submarket") or "",
                    "open": bool(s.get("exchange_is_open", 1))})
    return sorted(out, key=lambda r: (r["market"], r["submarket"], r["display"]))


def _words(hay: str, keys) -> Optional[str]:
    """Whole-word match, returning the key that hit. A substring test is wrong in both directions here:
    "dex" sits inside "index" so it tagged every symbol, and "step index" sits inside "Skew Step Index" so it
    closed a family that was never measured."""
    for k in keys:
        if re.search(r"\b" + re.escape(k.strip()) + r"\b", hay):
            return k
    return None


def tag(row: Dict) -> Optional[str]:
    """Which untested family this belongs to, by display name or - when Deriv sends no display name -
    by submarket. Returns None for a family already measured."""
    sub = (row.get("submarket") or "").strip().lower()
    if sub in STRUCTURED_SUBMARKETS:
        code = (row.get("symbol") or "").strip()
        if not any(re.fullmatch(p, code, re.I) for p in CLOSED_CODES):
            return STRUCTURED_SUBMARKETS[sub]
        return None
    return _tag_by_name(row)


def _tag_by_name(row: Dict) -> Optional[str]:
    """Which untested family a symbol belongs to, if any. Takes precedence over the closed list, because a
    Skew Step index is a Skew Step index whatever else its name contains."""
    hit = _words(f"{row['display']} {row['submarket']}".lower(), STRUCTURED)
    return STRUCTURED[hit] if hit else None


def is_closed(row: Dict) -> bool:
    """Drift already measured at zero, decided by the exact symbol code.

    Only the codes actually put through fit_scan and predictability are closed. A sibling in the same
    submarket with a different code (Multi Step beside Step Index) has been measured by nobody."""
    if tag(row):
        return False
    code = (row.get("symbol") or "").strip()
    return any(re.fullmatch(p, code, re.I) for p in CLOSED_CODES)


def save_csv(rows: Sequence[Dict], path: Optional[str] = None) -> str:
    path = path or os.path.join(DATA, "symbols.csv")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["symbol", "display", "market", "submarket", "open"])
        w.writeheader()
        w.writerows(rows)
    return path


def format_list(rows: Sequence[Dict], structured_only: bool = False) -> str:
    L: List[str] = []
    if structured_only:
        hits = [r for r in rows if tag(r)]
        L += [f"UNTESTED FAMILIES  ({len(hits)} symbols)", "",
              "These are the ones Deriv describes as having structure. Drift is NOT established for them,",
              "which is the whole reason to audit them.", "",
              "symbol              display                              why it is worth testing"]
        for r in hits:
            L.append(f"{r['symbol']:<19} {r['display'][:36]:<37} {tag(r)}")
        if hits:
            L += ["", "Run the audit on these:",
                  "  python3 research/analysis_checker/structure_audit.py --symbols "
                  + ",".join(r["symbol"] for r in hits[:8])]
        else:
            L += ["", "None found. Either this account cannot trade them, or Deriv names them differently in",
                  "the API than on the marketing pages. Try --grep with a word from the product name."]
        return "\n".join(L)

    by: Dict[str, List[Dict]] = {}
    for r in rows:
        by.setdefault(f"{r['market']} / {r['submarket']}", []).append(r)
    L.append(f"ACTIVE SYMBOLS  ({len(rows)} total)")
    for group, items in by.items():
        L += ["", f"{group}  ({len(items)})"]
        for r in items:
            mark = "  [untested]" if tag(r) else ("  [closed]" if is_closed(r) else "")
            L.append(f"  {r['symbol']:<19} {r['display'][:40]:<41}{'' if r['open'] else ' (shut)'}{mark}")
    n_new = sum(1 for r in rows if tag(r))
    n_old = sum(1 for r in rows if is_closed(r))
    L += ["", f"[closed] {n_old} symbols whose drift is already measured at zero. [untested] {n_new} worth auditing."]
    return "\n".join(L)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--structured", action="store_true", help="only the families whose drift is untested")
    ap.add_argument("--grep", default=None, help="filter on the code or display name")
    ap.add_argument("--gateways", action="store_true",
                    help="ask every gateway separately and compare what each serves")
    ap.add_argument("--market", default=None, help="filter on the market, e.g. derived or forex")
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--url", default=None)
    a = ap.parse_args(argv)
    if a.gateways:
        print("Asking each gateway in turn ...", flush=True)
        print()
        print(compare_gateways(fetch_all(verbose=True), a.grep))
        return
    rows = normalise(fetch(a.url))
    if a.market:
        rows = [r for r in rows if a.market.lower() in f"{r['market']} {r['submarket']}".lower()]
    if a.grep:
        # The submarket has to be searched too. Deriv's code for Step Index is "stpRNG", which contains no
        # "step", and the family word only appears in the submarket ("step_index"), so a grep over code and
        # display name alone silently misses an entire family that is sitting right there.
        n_before = len(rows)
        rows = [r for r in rows
                if re.search(a.grep, f"{r['symbol']} {r['display']} {r['market']} {r['submarket']}", re.I)]
        if not rows:
            raise SystemExit(f"nothing matched '{a.grep}' in the code, display name, market or submarket of "
                             f"{n_before} symbols. Run without --grep to see the full list.")
    if not rows:
        raise SystemExit("nothing matched")
    print(format_list(rows, a.structured))
    if a.save:
        print(f"\nsaved to {save_csv(rows)}")


if __name__ == "__main__":
    main()
