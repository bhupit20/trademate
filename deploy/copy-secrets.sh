#!/usr/bin/env bash
# Copy gitignored secrets from this Mac to the VPS. Run it on the Mac:
#   ./deploy/copy-secrets.sh ubuntu@203.0.113.10
# Live configs and exchange key files stay on the Mac.
set -euo pipefail

REMOTE="${1:?usage: deploy/copy-secrets.sh user@host}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
umask 077
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/trademate-secrets.XXXXXX")"
cleanup() { rm -rf "$STAGE"; }
trap cleanup EXIT

copy_if() {
  local src="$1"
  local dest="$2"
  if [[ -f "$src" ]]; then
    mkdir -p "$STAGE/$(dirname "$dest")"
    cp "$src" "$STAGE/$dest"
    echo "include $dest"
  else
    echo "skip $dest (not on this machine)"
  fi
}

copy_if "$ROOT/config/config.local.json" "config/config.local.json"
copy_if "$ROOT/config/stocks-api-login.txt" "config/stocks-api-login.txt"
copy_if "$ROOT/config/telegram.json" "config/telegram.json"
copy_if "$ROOT/config/upstox_token.json" "config/upstox_token.json"
copy_if "$ROOT/config/dashboard-login.txt" "config/dashboard-login.txt"
copy_if "${HOME}/.trademate/upstox_access_token" "home/upstox_access_token"
copy_if "$ROOT/deploy/trademate.env" "trademate.env"

if [[ -e "$STAGE/config/config.secrets.json" ]]; then
  echo "Refusing config.secrets.json. This host does not load exchange keys." >&2
  exit 1
fi
if find "$STAGE" -name '*.live.json' -print | grep -q .; then
  echo "Refusing a live config. This host stays on paper." >&2
  exit 1
fi

cp "$ROOT/deploy/install-copied-secrets.sh" "$STAGE/install-copied-secrets.sh"
chmod 700 "$STAGE/install-copied-secrets.sh"

# tar keeps the upload as one stream and avoids a world-readable scp window.
tar -C "$STAGE" -cf - . | ssh "$REMOTE" "rm -rf /tmp/trademate-secrets && mkdir -m 700 /tmp/trademate-secrets && tar -C /tmp/trademate-secrets -xf - && cp /tmp/trademate-secrets/install-copied-secrets.sh /tmp/trademate-install-secrets.sh && chmod 700 /tmp/trademate-install-secrets.sh"

if ssh "$REMOTE" 'test "$(id -u)" -eq 0'; then
  ssh "$REMOTE" "bash /tmp/trademate-install-secrets.sh; rm -f /tmp/trademate-install-secrets.sh"
else
  ssh "$REMOTE" "sudo bash /tmp/trademate-install-secrets.sh; sudo rm -f /tmp/trademate-install-secrets.sh"
fi

echo "Secrets are on the server. Fill any remaining passwords in /etc/trademate/trademate.env, then run sudo bash /opt/trademate/deploy/setup-vps.sh if the engines are not up yet."
