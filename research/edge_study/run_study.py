#!/usr/bin/env python3
"""
TIMI edge study command line.

  python3 research/edge_study/run_study.py fetch            # download data (about 3 minutes)
  python3 research/edge_study/run_study.py run --jobs 2     # real run plus placebo control
  python3 research/edge_study/run_study.py selftest         # offline check, no downloads

Results go to research/edge_study/results/<timestamp>/summary.md
"""
import argparse
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from edge_study import study  # noqa: E402
from edge_study import data_sources as ds  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
RESULTS = os.path.join(HERE, "results")


def selftest():
    """Synthetic data: two planted-edge series and four noise series."""
    from null_engine.calibrate import simulate_prices
    tmp = tempfile.mkdtemp(prefix="edge_selftest_")
    uni = []
    for i, phi in enumerate([0.0, 0.0, 0.0, 0.0, 0.20, 0.20]):
        name = f"SYN{i}_1d"
        px = simulate_prices(2500, phi, 300 + i)
        ds.save_series(os.path.join(tmp, name + ".csv"), [(k, p) for k, p in enumerate(px)])
        uni.append(dict(name=name, file=name + ".csv", source="x", symbol=name, interval="1d",
                        tf="1d", klass="synthetic_planted" if phi else "synthetic_noise", cost_bps=0.0))
    text = study.run_study(tmp, os.path.join(tmp, "results"), jobs=1, with_placebo=True,
                           universe=uni, families=["momentum"], n_sims=1000)
    print(text[:2500])
    shutil.rmtree(tmp, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--refresh", action="store_true", help="download again even if files exist")
    r = sub.add_parser("run")
    r.add_argument("--jobs", type=int, default=2)
    r.add_argument("--no-placebo", action="store_true")
    r.add_argument("--only", help="comma list of families, default all")
    sub.add_parser("selftest")
    a = ap.parse_args()
    if a.cmd == "selftest":
        return selftest()
    if a.cmd == "fetch":
        fails = study.fetch_all(DATA, study.build_universe(), a.refresh)
        print(f"\nDone. {len(fails)} failed." + ("".join("\n  " + x for x in fails) if fails else ""))
        return
    fams = a.only.split(",") if a.only else None
    study.run_study(DATA, RESULTS, jobs=a.jobs, with_placebo=not a.no_placebo, families=fams)


if __name__ == "__main__":
    main()
