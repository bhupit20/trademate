#!/usr/bin/env bash
# Daily Upstox login on the server. Run as root while an SSH tunnel
# forwards the Mac's 127.0.0.1:8082 to this host. See README "Run on a VPS".
set -euo pipefail

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run as root: sudo bash /opt/trademate/deploy/stocks-login.sh" >&2
  exit 1
fi

if [[ ! -f /etc/trademate/trademate.env ]]; then
  echo "Missing /etc/trademate/trademate.env." >&2
  exit 1
fi

cd /opt/trademate
# Quote the Upstox values. A raw source of the env file breaks on spaces.
eval "$(
  /opt/trademate/.venv/bin/python - <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, "/opt/trademate/deploy")
from render_host import load_env_file, shell_exports
print(
    shell_exports(
        load_env_file(Path("/etc/trademate/trademate.env")),
        ("UPSTOX_API_KEY", "UPSTOX_API_SECRET", "UPSTOX_REDIRECT_URI"),
    ),
    end="",
)
PY
)"

exec sudo -u trademate \
  --preserve-env=UPSTOX_API_KEY,UPSTOX_API_SECRET,UPSTOX_REDIRECT_URI \
  /opt/trademate/.venv/bin/trademate-cli stocks login
