#!/usr/bin/env bash
# Install TradeMate on a fresh Ubuntu 24.04 VPS. Safe to re-run.
# Does not replace /etc/trademate/trademate.env once that file exists.
# Engines stay off until the passwords in that file are real.
# See README "Run on a VPS".
set -euo pipefail

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run as root: sudo bash /opt/trademate/deploy/setup-vps.sh" >&2
  exit 1
fi

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
if [[ "$ROOT" != "/opt/trademate" ]]; then
  echo "Clone the repo to /opt/trademate and run deploy/setup-vps.sh from there." >&2
  echo "This copy is at $ROOT." >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y \
  python3 \
  python3-venv \
  python3-dev \
  python3-pip \
  build-essential \
  libffi-dev \
  libssl-dev \
  pkg-config \
  git \
  curl \
  ca-certificates \
  ufw \
  fail2ban \
  logrotate

if ! apt-get install -y caddy; then
  apt-get install -y debian-keyring debian-archive-keyring apt-transport-https gnupg
  install -d -m 755 /usr/share/keyrings
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' \
    | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' \
    | tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null
  apt-get update
  apt-get install -y caddy
fi

need_node=0
if ! command -v node >/dev/null 2>&1; then
  need_node=1
else
  major="$(node -p 'process.versions.node.split(".")[0]')"
  if [[ "$major" -lt 20 ]]; then
    need_node=1
  fi
fi
if [[ "$need_node" -eq 1 ]]; then
  curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
  apt-get install -y nodejs
fi

if ! id trademate >/dev/null 2>&1; then
  useradd --create-home --shell /bin/bash --user-group trademate
fi

mem_kb="$(awk '/MemTotal:/ {print $2}' /proc/meminfo)"
if [[ "$mem_kb" -lt 1800000 ]] && ! swapon --show | grep -q .; then
  if [[ ! -f /swapfile ]]; then
    fallocate -l 1G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=1024
    chmod 600 /swapfile
    mkswap /swapfile
  fi
  swapon /swapfile || true
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  echo "Added a 1 GB swap file. A 2 GB server is a better fit for the crypto engine."
fi

chown -R trademate:trademate /opt/trademate
sudo -u trademate python3 -m venv /opt/trademate/.venv
sudo -u trademate /opt/trademate/.venv/bin/pip install -U pip wheel
sudo -u trademate /opt/trademate/.venv/bin/pip install -e /opt/trademate
sudo -u trademate mkdir -p \
  /opt/trademate/user_data/logs \
  /opt/trademate/user_data/trademate \
  /home/trademate/.trademate
chmod 700 /home/trademate/.trademate
sudo -u trademate bash -lc 'cd /opt/trademate/dashboard && npm ci && npm run build'

install -d -m 755 /etc/trademate
if [[ ! -f /etc/trademate/trademate.env ]]; then
  install -m 600 -o root -g root \
    /opt/trademate/deploy/trademate.env.example \
    /etc/trademate/trademate.env
  echo "Created /etc/trademate/trademate.env from the example. Put real passwords in it."
else
  chown root:root /etc/trademate/trademate.env
  chmod 600 /etc/trademate/trademate.env
fi

install -m 644 /opt/trademate/deploy/systemd/trademate.target /etc/systemd/system/trademate.target
install -m 644 /opt/trademate/deploy/systemd/trademate-alerts.service /etc/systemd/system/trademate-alerts.service
install -m 644 /opt/trademate/deploy/systemd/trademate-crypto.service /etc/systemd/system/trademate-crypto.service
install -m 644 /opt/trademate/deploy/systemd/trademate-stocks.service /etc/systemd/system/trademate-stocks.service
install -m 644 /opt/trademate/deploy/systemd/trademate-dashboard.service /etc/systemd/system/trademate-dashboard.service
install -m 644 /opt/trademate/deploy/systemd/trademate-health.service /etc/systemd/system/trademate-health.service
install -m 644 /opt/trademate/deploy/systemd/trademate-health.timer /etc/systemd/system/trademate-health.timer
install -d -m 755 /etc/systemd/journald.conf.d
install -m 644 /opt/trademate/deploy/journald/trademate.conf /etc/systemd/journald.conf.d/trademate.conf
install -m 644 /opt/trademate/deploy/logrotate/trademate /etc/logrotate.d/trademate
install -m 644 /opt/trademate/deploy/fail2ban/caddy-auth.conf /etc/fail2ban/filter.d/caddy-auth.conf
install -m 644 /opt/trademate/deploy/fail2ban/trademate.conf /etc/fail2ban/jail.d/trademate.conf
install -d -m 755 /etc/systemd/system/caddy.service.d
install -m 644 /opt/trademate/deploy/systemd/caddy.service.d/trademate.conf /etc/systemd/system/caddy.service.d/trademate.conf

/opt/trademate/.venv/bin/python /opt/trademate/deploy/render_host.py \
  --env /etc/trademate/trademate.env \
  --root /opt/trademate
if [[ -f /opt/trademate/config/config.local.json ]]; then
  chown trademate:trademate /opt/trademate/config/config.local.json
  chmod 600 /opt/trademate/config/config.local.json
fi
chown -R trademate:trademate /opt/trademate

ufw allow OpenSSH
ufw allow 443/tcp comment 'TradeMate HTTPS'
ufw default deny incoming
ufw default allow outgoing
ufw --force enable

systemctl daemon-reload
systemctl restart systemd-journald || true
systemctl enable --now fail2ban
systemctl reload fail2ban || systemctl restart fail2ban

ready=0
if /opt/trademate/.venv/bin/python - <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, "/opt/trademate/deploy")
from render_host import load_env_file, secrets_ready
sys.exit(0 if secrets_ready(load_env_file(Path("/etc/trademate/trademate.env"))) else 1)
PY
then
  ready=1
fi

if [[ "$ready" -eq 1 ]]; then
  systemctl enable --now \
    trademate-alerts.service \
    trademate-crypto.service \
    trademate-stocks.service \
    trademate-dashboard.service \
    trademate.target \
    trademate-health.timer \
    caddy
  systemctl restart \
    trademate-alerts.service \
    trademate-crypto.service \
    trademate-stocks.service \
    trademate-dashboard.service
  systemctl reload caddy || systemctl restart caddy
  echo "TradeMate is starting. systemctl status trademate.target"
else
  systemctl disable --now \
    trademate.target \
    trademate-alerts.service \
    trademate-crypto.service \
    trademate-stocks.service \
    trademate-dashboard.service \
    trademate-health.timer \
    >/dev/null 2>&1 || true
  systemctl enable --now caddy || true
  systemctl restart caddy || true
  echo "Engines stay off until /etc/trademate/trademate.env has real passwords."
  echo "Edit that file, then run this script again."
fi

public_ip="$(curl -fsS --max-time 5 https://ifconfig.me || true)"
if [[ -n "$public_ip" ]]; then
  echo "Public IP: $public_ip"
  echo "Register this address in the Upstox developer app."
fi
