#!/usr/bin/env bash
# One command for the TradeMate dashboard on macOS or Linux.
# Serves the dev UI at http://127.0.0.1:5173.
# /api is proxied to the crypto bot on 127.0.0.1:8080.
# /stocks-api is proxied to the stock engine on 127.0.0.1:8081.
# /signals-api is proxied to trademate-cli alerts on 127.0.0.1:8083.
# Start that engine separately: PYTHONUNBUFFERED=1 trademate-cli stocks paper
set -euo pipefail
cd "$(dirname "$0")/../dashboard"
if [[ ! -d node_modules ]]; then
  npm install
fi
exec npm run dev
