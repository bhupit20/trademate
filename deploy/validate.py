#!/usr/bin/env python3
"""Check the VPS kit without systemd or Docker.

``python deploy/validate.py`` exits 0 when the units, the Caddy render, the
env example, and the shell scripts still describe a paper-only localhost stack.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UNITS = ROOT / "deploy" / "systemd"
RESTARTING = (
    "trademate-crypto.service",
    "trademate-stocks.service",
    "trademate-alerts.service",
    "trademate-dashboard.service",
)
SHELLS = (
    "deploy/setup-vps.sh",
    "deploy/copy-secrets.sh",
    "deploy/install-copied-secrets.sh",
    "deploy/stocks-login.sh",
)


def parse_unit(text: str) -> dict[str, dict[str, list[str]]]:
    sections: dict[str, dict[str, list[str]]] = {}
    current: str | None = None
    continued = ""
    for raw in text.splitlines():
        if continued:
            piece = raw.strip()
            if piece.endswith("\\"):
                continued = (continued + " " + piece[:-1].strip()).strip()
                continue
            raw = continued + " " + piece
            continued = ""
        elif raw.rstrip().endswith("\\") and "=" in raw:
            continued = raw.rstrip()[:-1].strip()
            continue
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            sections.setdefault(current, {})
            continue
        if current is None or "=" not in line:
            continue
        key, value = line.split("=", 1)
        sections[current].setdefault(key.strip(), []).append(value.strip())
    return sections


def _values(unit: dict[str, dict[str, list[str]]], section: str, key: str) -> list[str]:
    return unit.get(section, {}).get(key, [])


def _joined(unit: dict[str, dict[str, list[str]]], section: str, key: str) -> str:
    return " ".join(_values(unit, section, key))


def validate(root: Path | None = None) -> list[str]:
    base = root or ROOT
    errors: list[str] = []
    errors.extend(_units(base))
    errors.extend(_caddy_and_env(base))
    errors.extend(_scripts(base))
    return errors


def _units(base: Path) -> list[str]:
    errors: list[str] = []
    unit_dir = base / "deploy" / "systemd"
    for name in (*RESTARTING, "trademate-health.service", "trademate-health.timer", "trademate.target"):
        path = unit_dir / name
        if not path.is_file():
            errors.append(f"Missing {path.relative_to(base)}.")
            continue
        text = path.read_text(encoding="utf-8")
        if "TRADEMATE_WEBHOOK_LIVE=yes" in text or "0.0.0.0" in text or "stocks live" in text:
            errors.append(f"{name} must stay on paper and off the public interfaces.")
        if ".live.json" in text or "config.secrets.json" in text:
            errors.append(f"{name} must not load a live or exchange-secret config.")
    if errors and not unit_dir.is_dir():
        return errors
    for name in RESTARTING:
        path = unit_dir / name
        if not path.is_file():
            continue
        unit = parse_unit(path.read_text(encoding="utf-8"))
        if "on-failure" not in _values(unit, "Service", "Restart"):
            errors.append(f"{name} needs Restart=on-failure.")
        if "trademate" not in _values(unit, "Service", "User"):
            errors.append(f"{name} needs User=trademate.")
        if "/etc/trademate/trademate.env" not in _joined(unit, "Service", "EnvironmentFile"):
            errors.append(f"{name} needs EnvironmentFile=/etc/trademate/trademate.env.")
        if "/opt/trademate" not in _joined(unit, "Service", "WorkingDirectory"):
            errors.append(f"{name} needs WorkingDirectory=/opt/trademate.")
        start = _joined(unit, "Service", "ExecStart")
        if "paper_guard.py" not in start:
            errors.append(f"{name} must start through paper_guard.py.")
        if "trademate.target" not in _joined(unit, "Unit", "PartOf"):
            errors.append(f"{name} needs PartOf=trademate.target so a restart covers it.")
        if name == "trademate-crypto.service":
            if "--dry-run" not in start or "config/config.dry-run.json" not in start:
                errors.append("Crypto must run trademate-cli trade --dry-run with the dry-run config.")
            if " trade " not in f" {start} ":
                errors.append("Crypto ExecStart must run the trade command.")
        if name == "trademate-stocks.service":
            if "stocks paper" not in start or "config/config.stocks.paper.json" not in start:
                errors.append("Stocks must run trademate-cli stocks paper with the paper config.")
        if name == "trademate-alerts.service" and " alerts" not in start:
            errors.append("Alerts must run trademate-cli alerts.")
        if name == "trademate-dashboard.service" and "trademate.dashboard_server" not in start:
            errors.append("The dashboard unit must serve the built bundle.")
    health = unit_dir / "trademate-health.service"
    if health.is_file():
        unit = parse_unit(health.read_text(encoding="utf-8"))
        if "oneshot" not in _values(unit, "Service", "Type"):
            errors.append("trademate-health.service must be Type=oneshot.")
        if "on-failure" in _values(unit, "Service", "Restart"):
            errors.append("The health check must not restart itself in a loop.")
        if "healthcheck.py" not in _joined(unit, "Service", "ExecStart"):
            errors.append("trademate-health.service must run deploy/healthcheck.py.")
        if "trademate" not in _values(unit, "Service", "User"):
            errors.append("trademate-health.service needs User=trademate.")
    timer = unit_dir / "trademate-health.timer"
    if timer.is_file():
        unit = parse_unit(timer.read_text(encoding="utf-8"))
        if not _values(unit, "Timer", "OnUnitActiveSec"):
            errors.append("trademate-health.timer needs OnUnitActiveSec.")
        if "timers.target" not in _joined(unit, "Install", "WantedBy"):
            errors.append("trademate-health.timer needs WantedBy=timers.target.")
    target = unit_dir / "trademate.target"
    if target.is_file():
        unit = parse_unit(target.read_text(encoding="utf-8"))
        wants = _joined(unit, "Unit", "Wants")
        for name in RESTARTING:
            if name not in wants:
                errors.append(f"trademate.target must want {name}.")
        if "multi-user.target" not in _joined(unit, "Install", "WantedBy"):
            errors.append("trademate.target needs WantedBy=multi-user.target.")
    return errors


def _caddy_and_env(base: Path) -> list[str]:
    errors: list[str] = []
    sys.path.insert(0, str(base / "deploy"))
    import render_host  # noqa: PLC0415

    sample = render_host.render_caddy(
        site="trademate.example",
        user="trademate",
        acme_email="you@example.com",
    )
    errors.extend(_caddy_errors("rendered Caddyfile", sample))
    example = base / "deploy" / "caddy" / "Caddyfile"
    if not example.is_file():
        errors.append("Missing deploy/caddy/Caddyfile.")
    else:
        errors.extend(_caddy_errors("deploy/caddy/Caddyfile", example.read_text(encoding="utf-8")))
    env = base / "deploy" / "trademate.env.example"
    if not env.is_file():
        errors.append("Missing deploy/trademate.env.example.")
    else:
        text = env.read_text(encoding="utf-8")
        if "TRADEMATE_WEBHOOK_LIVE" in text:
            errors.append("The env example must not mention TRADEMATE_WEBHOOK_LIVE.")
        for key in render_host.REQUIRED:
            if f"{key}=" not in text:
                errors.append(f"The env example needs {key}.")
        if "replace-me" not in text:
            errors.append("The env example should keep placeholder values.")
    drop_in = base / "deploy" / "systemd" / "caddy.service.d" / "trademate.conf"
    if not drop_in.is_file() or "basicauth.env" not in drop_in.read_text(encoding="utf-8"):
        errors.append("Caddy needs a systemd drop-in that loads /etc/caddy/basicauth.env.")
    gitignore = (base / ".gitignore").read_text(encoding="utf-8") if (base / ".gitignore").is_file() else ""
    if "deploy/trademate.env" not in gitignore:
        errors.append(".gitignore must ignore deploy/trademate.env.")
    return errors


def _caddy_errors(label: str, text: str) -> list[str]:
    errors: list[str] = []
    if "basicauth" not in text or "{$TRADEMATE_BASIC_HASH}" not in text:
        errors.append(f"{label} needs basicauth with {{$TRADEMATE_BASIC_HASH}}.")
    if "auto_https disable_redirects" not in text:
        errors.append(f"{label} must disable the HTTP redirect so port 80 stays closed.")
    if "reverse_proxy 127.0.0.1:8088" not in text:
        errors.append(f"{label} must proxy to the dashboard on 127.0.0.1:8088.")
    if "0.0.0.0" in text or ":8080" in text or ":8081" in text or ":8083" in text:
        errors.append(f"{label} must not publish the engine ports.")
    if "/signals-api/webhook/signal" not in text:
        errors.append(f"{label} must expose the webhook path.")
    webhook_at = text.find("@webhook")
    auth_at = text.find("basicauth {")
    if webhook_at == -1 or auth_at == -1 or webhook_at > auth_at:
        errors.append(f"{label} must match the webhook before basic auth.")
    if not text.startswith("https://") and "\nhttps://" not in text:
        errors.append(f"{label} must listen with https:// so the public port is 443.")
    return errors


def _scripts(base: Path) -> list[str]:
    errors: list[str] = []
    setup = (base / "deploy" / "setup-vps.sh").read_text(encoding="utf-8") if (base / "deploy" / "setup-vps.sh").is_file() else ""
    if not setup:
        errors.append("Missing deploy/setup-vps.sh.")
    else:
        for needle in ("useradd", "ufw", "fail2ban", "OpenSSH", "443", "trademate.env", "caddy.service.d"):
            if needle not in setup:
                errors.append(f"setup-vps.sh must mention {needle}.")
        if "stocks live" in setup or "TRADEMATE_WEBHOOK_LIVE=yes" in setup:
            errors.append("setup-vps.sh must not enable live trading.")
    copy = (base / "deploy" / "copy-secrets.sh").read_text(encoding="utf-8") if (base / "deploy" / "copy-secrets.sh").is_file() else ""
    if "config.secrets.json" not in copy or "*.live.json" not in copy:
        errors.append("copy-secrets.sh must refuse live configs and exchange secret files.")
    for relative in SHELLS:
        path = base / relative
        if not path.is_file():
            errors.append(f"Missing {relative}.")
            continue
        result = subprocess.run(["bash", "-n", str(path)], check=False, capture_output=True, text=True)
        if result.returncode != 0:
            errors.append(f"{relative} failed bash -n: {result.stderr.strip()}")
    return errors


def main() -> int:
    errors = validate()
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    print("TradeMate deploy kit ok.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
