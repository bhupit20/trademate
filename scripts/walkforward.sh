#!/usr/bin/env bash
# Reproduce the in-sample / out-of-sample / monthly comparison.
# Parameters are fixed in the strategies. This script does not search them.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
if [[ -x .venv/bin/python ]]; then
  PY=".venv/bin/python"
fi
exec "$PY" scripts/walkforward.py "$@"
