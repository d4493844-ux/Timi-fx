#!/usr/bin/env bash
# Fetch the free public price data into research/edge_gate/data_src, then build the 5-minute cache.
# Run from the repo root:  bash research/edge_gate/get_data.sh
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p data_src && cd data_src
clone() {  # repo, folder, sparse paths...
  local repo=$1 dir=$2; shift 2
  [ -d "$dir" ] || git clone --depth 1 --filter=blob:none --no-checkout "https://github.com/$repo" "$dir"
  (cd "$dir" && git sparse-checkout init --no-cone && printf '%s\n' "$@" > .git/info/sparse-checkout && git checkout -q HEAD)
}
clone FutureSharks/financial-data financial-data \
  'pyfinancialdata/data/currencies/oanda/XAU_USD/' 'pyfinancialdata/data/currencies/oanda/NAS100_USD/' \
  'pyfinancialdata/data/currencies/oanda/EUR_JPY/' 'pyfinancialdata/data/currencies/oanda/EUR_USD/'
clone parshant65-lang/Gold-XAUUSD-1m-2020-2025-Historical-Data Gold-XAUUSD-1m-2020-2025-Historical-Data 'XAUUSD/'
clone Hugo966/qqq_etf_predictor qqq_etf_predictor 'Project/QQQ_historico_5m/QQQ_5min_data_20*.csv'
cd ..
python3 -m pip install -q pandas numpy scipy pyarrow
python3 run_all.py --build-cache
