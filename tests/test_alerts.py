"""Alerts, webhook signals, P&L after costs, and the kill switch.

These tests do not open a socket and do not call Telegram.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from trademate.control import flatten_paper
from trademate.pnl import Leg, crypto_pnl, stock_pnl
from trademate.risk_api import build_pnl_snapshot, install_api_extension
from trademate.risk_engine import RiskConfig, RiskEngine
from trademate.signals import SignalService
from trademate.stocks.calendar import IST
from trademate.stocks.service import StockService
from trademate.telegram import CommandSession, TelegramSettings, digest_due, redact
from tests.test_stocks import MORNING, make_engine

NOW = datetime(2026, 12, 9, 4, 30, tzinfo=timezone.utc)
SECRET = "topsecret"


def _risk() -> RiskEngine:
    return RiskEngine(RiskConfig(fee_rate=0.0, slippage_rate=0.0), 100_000, NOW)


def _buy(secret: str = SECRET, symbol: str = "RELIANCE", sl: float = 90, tp: float = 140) -> dict:
    return {
        "secret": secret,
        "engine": "stocks",
        "symbol": symbol,
        "side": "buy",
        "sl": sl,
        "tp": tp,
        "product": "MIS",
    }


def test_webhook_rejects_a_bad_reward_to_risk_and_a_bad_secret():
    risk = _risk()
    called: list[str] = []
    service = SignalService(SECRET, executor=lambda *_args: called.append("sent") or None, path=None)
    tight = service.submit(_buy(sl=99, tp=101), now=NOW, risk=risk, entry=100, positions={})
    assert tight["status"] == "rejected"
    assert tight["http"] == 409
    assert "reward/risk" in tight["reason"]
    assert called == []

    forged = service.submit(_buy(secret="someone-else"), now=NOW, risk=risk, entry=100, positions={})
    assert forged["http"] == 401
    assert forged["status"] == "rejected"
    missing = service.submit({key: value for key, value in _buy().items() if key != "secret"}, now=NOW, risk=risk, entry=100, positions={})
    assert missing["http"] == 401
    blob = json.dumps(service.log)
    assert "someone-else" not in blob
    assert SECRET not in blob

    live = service.submit(_buy(), now=NOW, risk=risk, entry=100, positions={}, dry_run=False)
    assert live["status"] == "rejected"
    assert "live webhook entries are off" in live["reason"]


def test_duplicate_signal_is_rejected():
    service = SignalService(SECRET, path=None)
    first = service.submit(_buy(symbol="INFY"), now=NOW, risk=_risk(), entry=100, positions={})
    assert first["status"] == "accepted"
    second = service.submit(
        _buy(symbol="INFY"),
        now=NOW + timedelta(seconds=5),
        risk=_risk(),
        entry=100,
        positions={},
    )
    assert second["status"] == "rejected"
    assert second["reason"] == "duplicate signal"


def test_commands_from_another_chat_are_ignored():
    session = CommandSession("4242")
    assert session.handle(999, "/killswitch", NOW) is None
    assert session.handle("999", "/killswitch confirm", NOW) is None
    assert session.handle("999", "/approve a1", NOW) is None
    assert session.confirm_until is None
    armed = session.handle("4242", "/killswitch", NOW)
    assert armed is not None and armed.action == "arm"
    assert session.handle("999", "/killswitch confirm", NOW) is None
    assert session.confirm_until is not None
    confirmed = session.handle(4242, "/killswitch confirm", NOW)
    assert confirmed is not None and confirmed.action == "kill"


def test_kill_switch_flattens_paper_positions(tmp_path):
    engine = make_engine(tmp_path)
    engine.start()
    engine.step(MORNING)
    assert engine.account.positions_list()
    result = flatten_paper(engine, MORNING)
    assert result["stopped"] is True
    assert result["remaining"] == []
    assert result["flattened"] == ["RELIANCE"]
    assert engine.state == "stopped"
    assert engine.account.positions_list() == []


def test_approval_timeout_cancels_and_blocks_a_late_approve():
    risk = _risk()
    placed: list[str] = []

    def _execute(request, _decision, _entry):
        placed.append(request.symbol)
        return None

    service = SignalService(
        SECRET,
        executor=_execute,
        approval_above={"stocks": 100},
        approval_timeout_seconds=30,
        path=None,
    )
    pending = service.submit(_buy(), now=NOW, risk=risk, entry=100, positions={})
    assert pending["status"] == "pending"
    assert pending["http"] == 202
    assert placed == []
    late = NOW + timedelta(seconds=31)
    updated = service.approve(pending["id"], late, risk=risk, entry=100, positions={})
    assert updated is not None
    assert updated["status"] == "cancelled"
    assert updated["reason"] == "approval timed out"
    assert placed == []

    fresh = SignalService(
        SECRET,
        executor=_execute,
        approval_above={"stocks": 100},
        approval_timeout_seconds=120,
        path=None,
    )
    held = fresh.submit(_buy(), now=NOW, risk=risk, entry=100, positions={})
    approved = fresh.approve(held["id"], NOW + timedelta(seconds=10), risk=risk, entry=100, positions={})
    assert approved is not None and approved["status"] == "accepted"
    assert placed == ["RELIANCE"]


def test_force_entry_route_uses_the_injected_clock(tmp_path):
    late = datetime(2026, 12, 9, 15, 20, tzinfo=IST)
    late_service = StockService(
        make_engine(tmp_path / "late"),
        "trademate",
        "secretsecret",
        "jwt-secret-value",
        clock=lambda: late,
    )
    token = _login(late_service)
    status, body = late_service.handle(
        "POST",
        "/api/v1/forceenter",
        {"Authorization": f"Bearer {token}"},
        json.dumps({"pair": "RELIANCE/INR", "side": "long"}).encode(),
    )
    assert status == 409
    assert "square-off" in body["detail"].lower()
    assert late_service.engine.account.positions_list() == []

    morning = StockService(
        make_engine(tmp_path / "morning"),
        "trademate",
        "secretsecret",
        "jwt-secret-value",
        clock=lambda: MORNING,
    )
    status, body = morning.handle(
        "POST",
        "/api/v1/forceenter",
        {"Authorization": f"Bearer {_login(morning)}"},
        json.dumps({"pair": "RELIANCE/INR", "side": "long"}).encode(),
    )
    assert status == 200
    assert body["quantity"] >= 1
    assert morning.engine.account.positions_list()


def test_pnl_splits_gross_fees_and_estimated_tax():
    stocks = stock_pnl([Leg("MIS", 10, 100, 110, 5), Leg("CNC", 1, 100, 80, 2)])
    assert stocks.gross == pytest.approx(80)
    assert stocks.fees == pytest.approx(7)
    assert stocks.tax_estimate == pytest.approx(0.30 * (100 - 5))
    assert "speculative" in stocks.tax_label.lower()
    assert "stcg" in stocks.tax_label.lower()
    assert stocks.disclaimer == "Estimate, not tax advice."
    assert stocks.net == pytest.approx(stocks.gross - stocks.fees - stocks.tax_estimate)

    crypto = crypto_pnl(
        [
            Leg("spot", 1, 100, 110, 0.2, 0.1),
            Leg("spot", 1, 50, 40, 0.1, 0.05),
        ]
    )
    assert crypto.gross == pytest.approx(0)
    assert crypto.fees == pytest.approx(0.3)
    assert crypto.slippage == pytest.approx(0.15)
    assert crypto.tax_estimate == pytest.approx(3.0)
    assert crypto.tds_estimate == pytest.approx(1.10 + 0.40)
    assert crypto.net == pytest.approx(crypto.gross - crypto.fees - crypto.slippage - crypto.tax_estimate)
    assert "30%" in crypto.tax_label
    assert crypto.disclaimer == "Estimate, not tax advice."

    snapshot = build_pnl_snapshot(
        {"stake_currency": "USDT", "dry_run": True, "trademate_risk": {"fee_rate": 0.001, "slippage_rate": 0.0005}},
        [
            {
                "is_open": False,
                "amount": 2,
                "open_rate": 10,
                "close_rate": 12,
                "fee_open_cost": 0.02,
                "fee_close_cost": 0.03,
            }
        ],
    )
    assert snapshot["gross"] == pytest.approx(4)
    assert snapshot["fees"] == pytest.approx(0.05)
    assert snapshot["tax_estimate"] == pytest.approx(1.2)
    assert snapshot["dry_run"] is True


def test_token_is_not_in_repr_and_summaries_follow_ist():
    settings = TelegramSettings(token="12345:SECRETTOKEN", chat_id="7")
    assert "SECRETTOKEN" not in repr(settings)
    assert redact("bot12345:SECRETTOKEN/sendMessage", settings.token).count("SECRETTOKEN") == 0
    afternoon = datetime(2026, 12, 9, 15, 35, tzinfo=IST)
    assert digest_due(afternoon, set()) == ["stocks-daily-2026-12-09"]
    night = datetime(2026, 12, 13, 23, 55, tzinfo=IST)
    assert night.weekday() == 6
    assert "crypto-daily-2026-12-13" in digest_due(night, set())
    assert any(key.startswith("weekly-") for key in digest_due(night, set()))


def test_pnl_route_is_registered():
    assert install_api_extension() is True
    from freqtrade.rpc.api_server.api_v1 import router

    paths = [getattr(route, "path", "") for route in router.routes]
    assert "/trademate/pnl" in paths
    assert "/trademate/risk" in paths


def _login(service: StockService) -> str:
    import base64

    raw = base64.b64encode(b"trademate:secretsecret").decode()
    status, body = service.handle("POST", "/api/v1/token/login", {"Authorization": f"Basic {raw}"}, b"")
    assert status == 200
    return body["access_token"]
