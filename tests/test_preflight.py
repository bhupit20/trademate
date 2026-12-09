"""Live-start preflight. These tests never call an exchange."""

import json
import subprocess
from pathlib import Path

import pytest

from trademate.cli import main, prepare_invocation
from trademate.preflight import default_strategy_checker, run_preflight
from trademate.withdrawal import WithdrawalCheck, check_withdrawal_permission

ROOT = Path(__file__).resolve().parents[1]
LIVE_RISK = {
    "max_deployed_pct": 0.5,
    "max_daily_loss_pct": 0.02,
    "max_weekly_loss_pct": 0.04,
    "risk_per_trade_pct": 0.005,
    "min_reward_risk": 3.0,
    "max_open_positions": 3,
    "max_asset_exposure_pct": 0.2,
    "max_capital_quote": 500,
}


def live_config(**overrides):
    config = {
        "dry_run": False,
        "strategy": "TradeMateTrend",
        "user_data_dir": str(ROOT / "user_data"),
        "available_capital": 500,
        "stake_currency": "USDT",
        "exchange": {"name": "kraken", "key": "kraken-test-key-0001", "secret": "kraken-test-secret-0001"},
        "trademate_risk": dict(LIVE_RISK),
        "api_server": {"enabled": True, "password": "local-dashboard-password"},
    }
    config.update(overrides)
    return config


def disabled(_exchange, _key, _secret):
    return WithdrawalCheck("disabled", "off")


def test_dry_run_skips_live_checks():
    report = run_preflight({"dry_run": True}, environ={})
    assert report.ok
    assert report.warnings


def test_live_example_is_refused_without_keys_or_confirmation():
    example = json.loads((ROOT / "config" / "config.live.example.json").read_text())
    assert example["dry_run"] is False
    assert example["exchange"]["key"] == ""
    assert example["exchange"]["secret"] == ""
    assert example["exchange"]["name"] == "binance"
    report = run_preflight(example, environ={}, withdrawal_checker=disabled)
    assert not report.ok
    text = " ".join(report.errors)
    assert "TRADEMATE_LIVE_CONFIRM" in text
    assert "API key" in text
    assert "API secret" in text


def test_confirm_flag_must_be_exact():
    report = run_preflight(live_config(), environ={"TRADEMATE_LIVE_CONFIRM": "YES"}, withdrawal_checker=disabled)
    assert not report.ok
    assert any("TRADEMATE_LIVE_CONFIRM=yes" in error for error in report.errors)


def test_live_preflight_passes_when_every_check_holds():
    report = run_preflight(
        live_config(),
        environ={"TRADEMATE_LIVE_CONFIRM": "yes"},
        withdrawal_checker=disabled,
        strategy_checker=lambda _cfg: (True, "ok"),
    )
    assert report.ok, report.errors


def test_withdrawal_permission_blocks_live_start():
    def enabled(_exchange, _key, _secret):
        return WithdrawalCheck("enabled", "on")

    report = run_preflight(
        live_config(),
        environ={"TRADEMATE_LIVE_CONFIRM": "yes"},
        withdrawal_checker=enabled,
        strategy_checker=lambda _cfg: (True, "ok"),
    )
    assert not report.ok
    assert any("withdraw" in error.lower() for error in report.errors)


def test_unknown_withdrawal_check_warns_but_does_not_block():
    def unknown(_exchange, _key, _secret):
        return WithdrawalCheck("unknown", "not checkable")

    report = run_preflight(
        live_config(),
        environ={"TRADEMATE_LIVE_CONFIRM": "yes"},
        withdrawal_checker=unknown,
        strategy_checker=lambda _cfg: (True, "ok"),
    )
    assert report.ok
    assert any("not checkable" in warning for warning in report.warnings)


def test_rejected_key_blocks():
    def rejected(_exchange, _key, _secret):
        return WithdrawalCheck("rejected", "The exchange rejected the API key.")

    report = run_preflight(
        live_config(),
        environ={"TRADEMATE_LIVE_CONFIRM": "yes"},
        withdrawal_checker=rejected,
        strategy_checker=lambda _cfg: (True, "ok"),
    )
    assert not report.ok
    assert any("rejected" in error for error in report.errors)


def test_looser_than_default_limits_are_refused():
    config = live_config()
    config["trademate_risk"]["max_deployed_pct"] = 0.8
    report = run_preflight(
        config,
        environ={"TRADEMATE_LIVE_CONFIRM": "yes"},
        withdrawal_checker=disabled,
        strategy_checker=lambda _cfg: (True, "ok"),
    )
    assert not report.ok
    assert any("max_deployed_pct" in error for error in report.errors)


def test_missing_capital_cap_is_refused():
    config = live_config()
    del config["trademate_risk"]["max_capital_quote"]
    report = run_preflight(
        config,
        environ={"TRADEMATE_LIVE_CONFIRM": "yes"},
        withdrawal_checker=disabled,
        strategy_checker=lambda _cfg: (True, "ok"),
    )
    assert not report.ok
    assert any("max_capital_quote" in error for error in report.errors)


def test_placeholder_keys_are_refused_and_not_echoed():
    config = live_config()
    config["exchange"] = {"name": "binance", "key": "YOUR_KEY", "secret": "YOUR_SECRET"}
    report = run_preflight(
        config,
        environ={"TRADEMATE_LIVE_CONFIRM": "yes"},
        withdrawal_checker=disabled,
        strategy_checker=lambda _cfg: (True, "ok"),
    )
    assert not report.ok
    assert "YOUR_KEY" not in " ".join(report.errors)


def test_strategy_must_use_the_risk_engine(tmp_path):
    strategies = tmp_path / "strategies"
    strategies.mkdir()
    (strategies / "plain.py").write_text("class Plain:\n    pass\n", encoding="utf-8")
    ok, detail = default_strategy_checker({"strategy": "Plain", "user_data_dir": str(tmp_path)})
    assert not ok
    assert "Risk Engine" in detail

    ok, detail = default_strategy_checker(
        {"strategy": "TradeMateTrend", "user_data_dir": str(ROOT / "user_data")}
    )
    assert ok, detail


def test_binance_withdrawal_parser_does_not_use_the_network():
    seen = {}

    def opener(request, timeout=10):
        seen["url"] = request.full_url
        seen["key"] = request.get_header("X-mbx-apikey")

        class Response:
            def read(self):
                return b'{"enableWithdrawals": false}'

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        return Response()

    result = check_withdrawal_permission("binance", "k" * 16, "s" * 16, opener=opener)
    assert result.status == "disabled"
    assert "apiRestrictions" in seen["url"]
    assert seen["key"] == "k" * 16
    assert ("s" * 16) not in result.detail

    def enabled(request, timeout=10):
        class Response:
            def read(self):
                return b'{"enableWithdrawals": true}'

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        return Response()

    assert check_withdrawal_permission("binance", "k" * 16, "s" * 16, opener=enabled).status == "enabled"


def test_binance_auth_failure_is_rejected():
    import io
    import urllib.error
    from email.message import EmailMessage

    def opener(request, timeout=10):
        raise urllib.error.HTTPError(
            request.full_url, 401, "no", EmailMessage(), io.BytesIO(b"{}")
        )

    result = check_withdrawal_permission("binance", "k" * 16, "s" * 16, opener=opener)
    assert result.status == "rejected"


def test_unreachable_exchange_is_unknown_and_other_venues_are_not_pretended():
    def opener(request, timeout=10):
        raise TimeoutError("down")

    result = check_withdrawal_permission("binance", "k" * 16, "s" * 16, opener=opener)
    assert result.status == "unknown"
    other = check_withdrawal_permission("kraken", "k" * 16, "s" * 16, opener=opener)
    assert other.status == "unknown"


def test_prepare_blocks_live_trade_without_confirmation(tmp_path):
    path = tmp_path / "config.live.json"
    path.write_text(json.dumps(live_config()), encoding="utf-8")
    prepared = prepare_invocation(["trade", "--config", str(path)], {})
    assert prepared.action == "blocked"
    assert prepared.report is not None
    assert any("TRADEMATE_LIVE_CONFIRM" in error for error in prepared.report.errors)


def test_prepare_dry_run_delegates(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"dry_run": True, "exchange": {"name": "binance"}}), encoding="utf-8")
    prepared = prepare_invocation(["trade", "--config", str(path)], {})
    assert prepared.action == "delegate"
    assert prepared.report is None


def test_prepare_dry_run_flag_overrides_a_live_file(tmp_path):
    path = tmp_path / "config.live.json"
    path.write_text(json.dumps(live_config()), encoding="utf-8")
    prepared = prepare_invocation(["trade", "--config", str(path), "--dry-run"], {})
    assert prepared.action == "delegate"


def test_prepare_passes_with_env_keys_and_exports_them_for_the_engine(tmp_path):
    path = tmp_path / "config.live.json"
    config = live_config()
    config["exchange"] = {"name": "kraken", "key": "", "secret": ""}
    path.write_text(json.dumps(config), encoding="utf-8")
    key = "env-test-key-0001"
    secret = "env-test-secret-0001"
    prepared = prepare_invocation(
        ["trade", "--config", str(path), "--strategy", "TradeMateTrend"],
        {
            "TRADEMATE_LIVE_CONFIRM": "yes",
            "TRADEMATE_EXCHANGE_KEY": key,
            "TRADEMATE_EXCHANGE_SECRET": secret,
        },
    )
    assert prepared.action == "delegate", prepared.report.errors if prepared.report else prepared
    assert prepared.report is not None and prepared.report.ok
    exports = dict(prepared.env_updates)
    assert exports["FREQTRADE__EXCHANGE__KEY"] == key
    assert exports["FREQTRADE__EXCHANGE__SECRET"] == secret
    blob = " ".join(prepared.report.errors + prepared.report.warnings)
    assert key not in blob
    assert secret not in blob


def test_prepare_merges_gitignored_secrets_file(tmp_path):
    config_path = tmp_path / "config.live.json"
    config = live_config()
    config["exchange"] = {"name": "kraken", "key": "", "secret": ""}
    config_path.write_text(json.dumps(config), encoding="utf-8")
    secret = "file-test-secret-0001"
    (tmp_path / "config.secrets.json").write_text(
        json.dumps({"exchange": {"key": "file-test-key-0001", "secret": secret}}),
        encoding="utf-8",
    )
    prepared = prepare_invocation(
        ["trade", "--config", str(config_path)],
        {"TRADEMATE_LIVE_CONFIRM": "yes"},
    )
    assert prepared.action == "delegate", prepared.report.errors if prepared.report else prepared
    assert any(str(tmp_path / "config.secrets.json") in arg for arg in prepared.argv)
    assert secret not in " ".join((prepared.report.errors + prepared.report.warnings) if prepared.report else ())


def test_live_check_exits_nonzero_without_starting(tmp_path, capsys):
    path = tmp_path / "config.live.json"
    path.write_text(json.dumps(live_config()), encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        main(["live-check", "--config", str(path)])
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert "TRADEMATE_LIVE_CONFIRM" in captured.err


def test_secrets_files_are_ignored_and_the_example_is_not():
    ignored = subprocess.run(["git", "check-ignore", "-q", "config/config.secrets.json"], cwd=ROOT)
    assert ignored.returncode == 0
    live = subprocess.run(["git", "check-ignore", "-q", "config/config.live.json"], cwd=ROOT)
    assert live.returncode == 0
    example = subprocess.run(["git", "check-ignore", "-q", "config/config.live.example.json"], cwd=ROOT)
    assert example.returncode == 1
    local = subprocess.run(["git", "check-ignore", "-q", "config/config.local.json"], cwd=ROOT)
    assert local.returncode == 0
