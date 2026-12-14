"""The VPS kit stays on paper, localhost, and a config systemd would accept.

These tests do not start systemd, Docker, or Caddy.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
import subprocess
import sys
import urllib.error

import pytest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy"))

import healthcheck  # noqa: E402
import paper_guard  # noqa: E402
import render_host  # noqa: E402
import validate  # noqa: E402

NOW = datetime(2026, 12, 14, 4, 0, tzinfo=timezone.utc)


def _paper_tree(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (config / "config.dry-run.json").write_text('{"dry_run": true}\n', encoding="utf-8")
    (config / "config.stocks.paper.json").write_text('{"dry_run": true}\n', encoding="utf-8")


def _exec_command(name: str) -> list[str]:
    text = (ROOT / "deploy" / "systemd" / name).read_text(encoding="utf-8")
    unit = validate.parse_unit(text)
    start = " ".join(unit["Service"]["ExecStart"])
    parts = start.split()
    return parts[parts.index("--") + 1 :]


def test_deploy_kit_validates():
    errors = validate.validate(ROOT)
    assert errors == []


def test_shipped_configs_stay_on_paper():
    for name in ("config.dry-run.json", "config.stocks.paper.json"):
        payload = json.loads((ROOT / "config" / name).read_text(encoding="utf-8"))
        assert payload["dry_run"] is True


def test_unit_commands_pass_the_paper_guard():
    for name in (
        "trademate-crypto.service",
        "trademate-stocks.service",
        "trademate-alerts.service",
        "trademate-dashboard.service",
    ):
        assert paper_guard.refuse_reason(_exec_command(name), {}, ROOT) is None


def test_paper_guard_refuses_live_commands(tmp_path):
    _paper_tree(tmp_path)
    assert paper_guard.refuse_reason(["trademate-cli", "trade", "--config", "config/config.dry-run.json"], {}, tmp_path)
    assert paper_guard.refuse_reason(
        ["trademate-cli", "trade", "--dry-run", "--config", "config/config.live.json"],
        {},
        tmp_path,
    )
    assert "stocks live" in paper_guard.refuse_reason(["trademate-cli", "stocks", "live"], {}, tmp_path)
    assert paper_guard.refuse_reason(["trademate-cli", "alerts"], {"TRADEMATE_WEBHOOK_LIVE": "yes"}, tmp_path)
    live = tmp_path / "config" / "config.dry-run.json"
    live.write_text('{"dry_run": false}\n', encoding="utf-8")
    reason = paper_guard.refuse_reason(
        ["trademate-cli", "trade", "--dry-run", "--config", "config/config.dry-run.json"],
        {},
        tmp_path,
    )
    assert reason and "dry_run" in reason
    (tmp_path / "config" / "config.secrets.json").write_text("{}\n", encoding="utf-8")
    assert "config.secrets.json" in (paper_guard.refuse_reason(["trademate-cli", "alerts"], {}, tmp_path) or "")


def test_paper_guard_strips_live_switches():
    cleaned = paper_guard.scrub_environ(
        {
            "TRADEMATE_WEBHOOK_LIVE": "yes",
            "TRADEMATE_LIVE_CONFIRM": "yes",
            "TRADEMATE_EXCHANGE_KEY": "secret",
            "FREQTRADE__EXCHANGE__SECRET": "secret",
            "UPSTOX_API_KEY": "keep",
            "PATH": "/usr/bin",
        }
    )
    assert cleaned["FREQTRADE__DRY_RUN"] == "true"
    assert cleaned["UPSTOX_API_KEY"] == "keep"
    assert "TRADEMATE_WEBHOOK_LIVE" not in cleaned
    assert "TRADEMATE_EXCHANGE_KEY" not in cleaned
    assert "FREQTRADE__EXCHANGE__SECRET" not in cleaned


def test_health_alerts_after_two_misses_and_clears():
    slot, message = healthcheck.transition(
        None,
        up=False,
        now=NOW,
        down_text="down",
        still_text="still",
        up_text="up",
    )
    assert message is None
    assert slot["failures"] == 1
    slot, message = healthcheck.transition(
        slot,
        up=False,
        now=NOW + timedelta(minutes=1),
        down_text="down",
        still_text="still",
        up_text="up",
    )
    assert message == "down"
    slot, message = healthcheck.transition(
        slot,
        up=False,
        now=NOW + timedelta(hours=6, minutes=1),
        down_text="down",
        still_text="still",
        up_text="up",
    )
    assert message == "still"
    slot, message = healthcheck.transition(
        slot,
        up=True,
        now=NOW + timedelta(hours=7),
        down_text="down",
        still_text="still",
        up_text="up",
    )
    assert message == "up"
    assert slot["alerted"] is False


def test_paper_problem_flags_live_settings(tmp_path):
    _paper_tree(tmp_path)
    assert healthcheck.paper_problem({}, tmp_path) is None
    assert healthcheck.paper_problem({"TRADEMATE_WEBHOOK_LIVE": "yes"}, tmp_path)
    (tmp_path / "config" / "gone.live.json").write_text("{}\n", encoding="utf-8")
    assert "gone.live.json" in healthcheck.paper_problem({}, tmp_path)


def test_probe_treats_stocks_401_as_an_answer():
    def opener(request, timeout=5):
        raise urllib.error.HTTPError(request.full_url, 401, "no", None, io.BytesIO(b""))

    assert healthcheck.probe_status("http://127.0.0.1:8081/api/v1/ping", opener) == 401

    def refused(request, timeout=5):
        raise OSError("connection refused")

    assert healthcheck.probe_status("http://127.0.0.1:8080/api/v1/ping", refused) is None


def test_run_sends_one_telegram_when_a_process_stays_down(tmp_path, monkeypatch):
    _paper_tree(tmp_path)
    sent: list[str] = []

    class Notifier:
        def send(self, text: str) -> bool:
            sent.append(text)
            return True

    monkeypatch.setattr(healthcheck, "make_notifier", lambda _env: Notifier())

    def refused(request, timeout=5):
        raise OSError("down")

    state = tmp_path / "health.json"
    assert healthcheck.run({}, opener=refused, state_path=state, root=tmp_path, now=NOW) == 1
    assert sent == []
    assert healthcheck.run({}, opener=refused, state_path=state, root=tmp_path, now=NOW + timedelta(minutes=1)) == 1
    assert sent
    assert "crypto" in sent[0]
    assert "stopped answering" in sent[0]


def test_caddy_keeps_the_password_hash_out_of_the_file():
    rendered = render_host.render_caddy(
        site="bot.example",
        user="trademate",
        acme_email="owner@example.net",
    )
    assert "{$TRADEMATE_BASIC_HASH}" in rendered
    assert "super-secret-password" not in rendered
    assert "auto_https disable_redirects" in rendered
    errors = render_host.readiness_errors(
        {
            "TRADEMATE_BASIC_PASSWORD": "replace-me",
            "TRADEMATE_API_PASSWORD": "x",
            "TRADEMATE_STOCKS_API_PASSWORD": "x",
            "TRADEMATE_STOCKS_JWT_SECRET": "x",
            "TRADEMATE_WEBHOOK_SECRET": "x",
        }
    )
    assert errors
    assert render_host.secrets_ready(
        {
            "TRADEMATE_BASIC_PASSWORD": "browser-secret",
            "TRADEMATE_API_PASSWORD": "crypto-secret",
            "TRADEMATE_STOCKS_API_PASSWORD": "stocks-secret",
            "TRADEMATE_STOCKS_JWT_SECRET": "jwt-secret",
            "TRADEMATE_WEBHOOK_SECRET": "hook-secret",
        }
    )


def test_rendered_caddyfile_listens_on_443_only():
    caddy = shutil.which("caddy")
    if caddy is None:
        pytest.skip("caddy is not installed")
    rendered = render_host.render_caddy(site="bot.example", user="trademate", acme_email="owner@example.net")
    path = Path("/tmp/trademate-caddyfile-test")
    path.write_text(rendered, encoding="utf-8")
    hashed = subprocess.run(
        [caddy, "hash-password", "--plaintext", "browser-secret"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    adapted = subprocess.run(
        [caddy, "adapt", "--config", str(path), "--adapter", "caddyfile"],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "TRADEMATE_BASIC_HASH": hashed},
    )
    # caddy adapt prints logs on stderr and JSON on stdout
    payload = json.loads(adapted.stdout)
    servers = payload["apps"]["http"]["servers"]
    listens = [item for server in servers.values() for item in server.get("listen", [])]
    assert listens == [":443"]
    blob = json.dumps(payload)
    assert "127.0.0.1:8088" in blob
    assert "browser-secret" not in blob
    assert hashed in blob


def test_shell_exports_quote_passwords():
    text = render_host.shell_exports(
        {"UPSTOX_API_SECRET": "pa ss'word"},
        ("UPSTOX_API_SECRET",),
    )
    assert text == "export UPSTOX_API_SECRET='pa ss'\"'\"'word'\n"


def test_crypto_config_stays_on_loopback_and_paper(tmp_path):
    path = tmp_path / "config.local.json"
    path.write_text(
        json.dumps({"dry_run": False, "exchange": {"key": "nope"}, "api_server": {"listen_ip_address": "0.0.0.0"}}),
        encoding="utf-8",
    )
    assert render_host.ensure_crypto_config(
        path,
        {
            "TRADEMATE_API_USERNAME": "trademate",
            "TRADEMATE_API_PASSWORD": "crypto-secret",
            "TRADEMATE_API_JWT_SECRET": "jwt-secret-value",
        },
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["dry_run"] is True
    assert "exchange" not in payload
    assert payload["api_server"]["listen_ip_address"] == "127.0.0.1"
    assert payload["api_server"]["listen_port"] == 8080
    assert payload["api_server"]["password"] == "crypto-secret"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
