#!/usr/bin/env bash
# One command for the TradeMate dashboard on macOS or Linux.
# Serves the dev UI at http://127.0.0.1:5173 and proxies /api to the bot on 127.0.0.1:8080.
set -euo pipefail
cd "$(dirname "$0")/../dashboard"
if [[ ! -d node_modules ]]; then
  npm install
fi
exec npm run dev
