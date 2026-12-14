#!/usr/bin/env bash
# Runs on the server as root. deploy/copy-secrets.sh uploads the files first.
set -euo pipefail

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run as root." >&2
  exit 1
fi

STAGE=/tmp/trademate-secrets
if [[ ! -d "$STAGE" ]]; then
  echo "Missing $STAGE." >&2
  exit 1
fi

install -d -m 755 -o trademate -g trademate /opt/trademate/config
install -d -m 700 -o trademate -g trademate /home/trademate/.trademate

shopt -s nullglob
for file in "$STAGE/config"/*; do
  name="$(basename "$file")"
  case "$name" in
    *.live.json|config.secrets.json)
      echo "Refusing $name. This host stays on paper." >&2
      exit 1
      ;;
  esac
  install -m 600 -o trademate -g trademate "$file" "/opt/trademate/config/$name"
  echo "installed config/$name"
done

if [[ -f "$STAGE/home/upstox_access_token" ]]; then
  install -m 600 -o trademate -g trademate \
    "$STAGE/home/upstox_access_token" \
    /home/trademate/.trademate/upstox_access_token
  echo "installed ~/.trademate/upstox_access_token"
fi

if [[ -f "$STAGE/trademate.env" ]]; then
  install -d -m 755 /etc/trademate
  install -m 600 -o root -g root "$STAGE/trademate.env" /etc/trademate/trademate.env
  echo "installed /etc/trademate/trademate.env"
fi

rm -rf "$STAGE"

if [[ -x /opt/trademate/.venv/bin/python && -f /etc/trademate/trademate.env ]]; then
  /opt/trademate/.venv/bin/python /opt/trademate/deploy/render_host.py \
    --env /etc/trademate/trademate.env \
    --root /opt/trademate \
    || echo "render_host did not finish. Run sudo bash /opt/trademate/deploy/setup-vps.sh."
  if [[ -f /opt/trademate/config/config.local.json ]]; then
    chown trademate:trademate /opt/trademate/config/config.local.json
    chmod 600 /opt/trademate/config/config.local.json
  fi
fi

if systemctl is-enabled trademate.target >/dev/null 2>&1; then
  systemctl restart \
    trademate-alerts.service \
    trademate-crypto.service \
    trademate-stocks.service \
    trademate-dashboard.service \
    || true
fi
if systemctl is-active caddy >/dev/null 2>&1; then
  systemctl reload caddy || systemctl restart caddy || true
fi
