#!/usr/bin/env bash
# Build the dashboard and serve it at http://127.0.0.1:8088.
# /api proxies to the crypto bot. /stocks-api proxies to the stock engine.
# /signals-api proxies to trademate-cli alerts on 127.0.0.1:8083.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/dashboard"
if [[ ! -d node_modules ]]; then
  npm install
fi
npm run build
cd "$ROOT"
exec python3 -m trademate.dashboard_server
