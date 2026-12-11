#!/usr/bin/env python3
"""
Pull Deriv's full instrument specification table, including every swap rate, without leaving the terminal.

The table is built by JavaScript and paginated ten rows at a time, so a plain HTTP request returns nothing
useful: the rows are not in the HTML. This renders the page in headless Chromium, clicks through the
pagination, and writes one CSV the swap audit can read.

    python3 research/analysis_checker/spec_scrape.py                 # scrape, save, then audit
    python3 research/analysis_checker/spec_scrape.py --html saved.html   # parse a page you already saved
    python3 research/analysis_checker/spec_scrape.py --install        # just install the browser

It always saves the rendered HTML next to the CSV. If the parsing misses, that file is the evidence: the
page's own markup, after JavaScript, which can be parsed offline without guessing at selectors again.

Needs about 150 MB for the Chromium download, once.
"""
import argparse
import csv
import html as htmllib
import os
import re
import subprocess
import sys
from typing import Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
SPEC_URL = "https://deriv.com/trading-specifications"
CSV_PATH = os.path.join(DATA, "deriv_specs.csv")
HTML_PATH = os.path.join(DATA, "deriv_specs.html")

NUM = r"-?[\d,]*\.?\d+"


# ---------------------------------------------------------------- parsing (testable without a browser)

def _cells(row_html: str) -> List[str]:
    out = []
    for m in re.finditer(r"<t[dh][^>]*>(.*?)</t[dh]>", row_html, re.S | re.I):
        txt = re.sub(r"<[^>]+>", " ", m.group(1))
        out.append(re.sub(r"\s+", " ", htmllib.unescape(txt)).strip())
    return out


def parse_spec_html(html: str) -> Tuple[List[str], List[List[str]]]:
    """Headers and rows from the rendered table. Finds the swap columns by name rather than by position,
    because the column order differs between Deriv's regional sites."""
    rows = [_cells(r) for r in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S | re.I)]
    rows = [r for r in rows if r]
    if not rows:
        return [], []
    header = max((r for r in rows), key=lambda r: sum(1 for c in r if re.search(r"swap", c, re.I)), default=[])
    if not any(re.search(r"swap", c, re.I) for c in header):
        header = rows[0]
    body = [r for r in rows if r is not header and len(r) >= 3
            and re.match(r"^[A-Za-z][A-Za-z0-9 ._/+-]{2,}$", r[0]) and any(re.search(NUM, c) for c in r[1:])]
    return header, body


def to_swap_table(header: Sequence[str], body: Sequence[Sequence[str]]) -> Dict[str, Tuple[float, float, float, float]]:
    """Maps the parsed rows onto what swap_audit wants: instrument -> (swap long, swap short, contract, spread)."""
    def col(*pats) -> Optional[int]:
        for i, h in enumerate(header):
            for p in pats:
                if re.search(p, h, re.I):
                    return i
        return None

    i_long, i_short = col(r"swap\s*long"), col(r"swap\s*short")
    i_cs, i_sp = col(r"contract\s*size"), col(r"min\s*spread")
    if i_long is None or i_short is None:
        raise ValueError(f"no swap long/short columns in: {list(header)}")

    def num(cells, i, default=float("nan")) -> float:
        if i is None or i >= len(cells):
            return default
        m = re.search(NUM, cells[i].replace(",", ""))
        return float(m.group()) if m else default

    out: Dict[str, Tuple[float, float, float, float]] = {}
    for r in body:
        sl, ss = num(r, i_long), num(r, i_short)
        if sl != sl or ss != ss:
            continue
        name = re.sub(r"\s+", "", r[0]).upper()
        out[name] = (sl, ss, num(r, i_cs, 100000.0), num(r, i_sp))
    return out


def write_csv(table: Dict[str, Tuple[float, float, float, float]], path: str = CSV_PATH) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["instrument", "swap_long", "swap_short", "contract_size", "min_spread"])
        for k, v in sorted(table.items()):
            w.writerow([k, *v])
    return path


# ---------------------------------------------------------------- browser

def install_browser() -> None:
    print("installing playwright and chromium (about 150 MB, once) ...", flush=True)
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "--user", "playwright"])
    subprocess.check_call([sys.executable, "-m", "playwright", "install", "chromium"])
    subprocess.call([sys.executable, "-m", "playwright", "install-deps", "chromium"])


def scrape(url: str = SPEC_URL, max_pages: int = 40, timeout: int = 45000) -> Tuple[str, Dict]:
    """Renders the page, clicks through every tab and page, and returns the accumulated HTML and table."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        install_browser()
        from playwright.sync_api import sync_playwright

    chunks: List[str] = []
    table: Dict[str, Tuple[float, float, float, float]] = {}
    with sync_playwright() as pw:
        br = pw.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
        pg = br.new_page(viewport={"width": 1600, "height": 1200})
        pg.goto(url, timeout=timeout, wait_until="domcontentloaded")
        try:
            pg.wait_for_selector("table tr", timeout=timeout)
        except Exception:
            print("  no table appeared; saving the page anyway so it can be parsed offline", flush=True)

        tabs = pg.locator("button:has-text('Forex'), a:has-text('Forex'), [role=tab]")
        n_tabs = tabs.count()
        print(f"  {n_tabs} tab-like controls on the page", flush=True)
        for t in range(max(n_tabs, 1)):
            if n_tabs:
                try:
                    tabs.nth(t).click(timeout=4000)
                    pg.wait_for_timeout(1200)
                except Exception:
                    continue
            for p in range(max_pages):
                h = pg.content()
                chunks.append(h)
                before = len(table)
                try:
                    hdr, body = parse_spec_html(h)
                    table.update(to_swap_table(hdr, body))
                except ValueError:
                    pass
                print(f"  tab {t + 1}, page {p + 1}: {len(table)} instruments collected "
                      f"(+{len(table) - before})", flush=True)
                nxt = pg.locator("button[aria-label*='ext' i], button:has-text('Next'), "
                                 "[aria-label='Go to next page'], li:has-text('Next') button")
                if not nxt.count():
                    break
                try:
                    first = nxt.first
                    if first.is_disabled():
                        break
                    first.click(timeout=4000)
                    pg.wait_for_timeout(1000)
                except Exception:
                    break
        br.close()
    return "\n<!-- page break -->\n".join(chunks), table


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--html", default=None, help="parse a saved rendered page instead of scraping")
    ap.add_argument("--install", action="store_true", help="install playwright and chromium, then stop")
    ap.add_argument("--url", default=SPEC_URL)
    ap.add_argument("--no-audit", action="store_true")
    a = ap.parse_args(argv)
    if a.install:
        install_browser()
        return
    if a.html:
        with open(a.html, encoding="utf-8", errors="replace") as f:
            html = f.read()
        hdr, body = parse_spec_html(html)
        print(f"headers: {hdr}")
        print(f"{len(body)} data rows")
        table = to_swap_table(hdr, body)
    else:
        html, table = scrape(a.url)
        os.makedirs(DATA, exist_ok=True)
        with open(HTML_PATH, "w", encoding="utf-8") as f:
            f.write(html)
        print(f"rendered page saved to {HTML_PATH}", flush=True)
    if not table:
        print("\nNo swap rows were parsed. The rendered page is saved above; send it over and it can be\n"
              "parsed offline without guessing at the page's markup again.")
        return
    print(f"\n{len(table)} instruments with swap figures -> {write_csv(table)}")
    if not a.no_audit:
        from analysis_checker import swap_audit as sa
        print()
        print(sa.format_audit(sa.audit(table)))


if __name__ == "__main__":
    main()
