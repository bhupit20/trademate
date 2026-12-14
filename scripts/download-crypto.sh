#!/usr/bin/env bash
# Re-download clean Binance spot 4h and 1d candles into user_data/data/binance.
#
# Tries the exchange download with --erase first. If api.binance.com is
# blocked, the script erases that directory and refills it from
# data.binance.vision (no API key). Either path replaces the stored candles.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
if [[ -x .venv/bin/python ]]; then
  PY=".venv/bin/python"
fi

if "$PY" - <<'PY'
import urllib.request
try:
    urllib.request.urlopen("https://api.binance.com/api/v3/ping", timeout=15)
except Exception:
    raise SystemExit(1)
PY
then
  if "$PY" -m trademate download-data \
      --config config/config.dry-run.json \
      --userdir user_data \
      -t 4h 1d \
      --timerange 20210101- \
      --erase
  then
    exit 0
  fi
  echo "download-data --erase failed. Erasing user_data/data/binance and using data.binance.vision."
else
  echo "api.binance.com did not answer. Erasing user_data/data/binance and using data.binance.vision."
fi

exec "$PY" scripts/walkforward.py --download-only --erase --skip-stocks
