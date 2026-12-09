#!/usr/bin/env bash
# Build the dashboard and serve it at http://127.0.0.1:8088, proxying /api to the bot.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/dashboard"
if [[ ! -d node_modules ]]; then
  npm install
fi
npm run build
cd "$ROOT"
exec python3 -m trademate.dashboard_server
