"""Risk snapshot and the REST route that publishes it."""

import json
from datetime import datetime, timezone

import pytest

from trademate.risk_api import build_risk_snapshot, install_api_extension, positions_from_rpc
from trademate.risk_engine import RiskConfig, RiskEngine

T0 = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


def test_snapshot_without_state_still_reports_limits(tmp_path):
    snapshot = build_risk_snapshot(
        {
            "dry_run": True,
            "stake_currency": "USDT",
            "user_data_dir": str(tmp_path),
            "trademate_risk": {"max_deployed_pct": 0.5, "max_capital_quote": 500},
        },
        [],
        state_path=tmp_path / "missing.json",
    )
    assert snapshot["active"] is True
    assert snapshot["state_found"] is False
    assert snapshot["max_deployed_pct"] == 0.5
    assert snapshot["max_capital_quote"] == 500
    assert snapshot["deployed"] == 0
    assert snapshot["dry_run"] is True
    assert snapshot["daily_loss_pct"] is None


def test_snapshot_reads_saved_state_and_open_stakes(tmp_path):
    cfg = RiskConfig(fee_rate=0.0, slippage_rate=0.0)
    engine = RiskEngine(cfg, 1_000, T0)
    engine.update_equity(980, T0)
    path = tmp_path / "risk_state.json"
    path.write_text(json.dumps(engine.to_dict()), encoding="utf-8")
    snapshot = build_risk_snapshot(
        {"dry_run": True, "stake_currency": "USDT", "trademate_risk": {"max_deployed_pct": 0.5}},
        [{"pair": "BTC/USDT", "stake_amount": 100, "is_open": True}],
        bot_state="running",
        state_path=path,
    )
    assert snapshot["active"] is True
    assert snapshot["state_found"] is True
    assert snapshot["equity"] == 980
    assert snapshot["daily_loss_pct"] == pytest.approx(0.02)
    assert snapshot["deployed"] == 100
    assert snapshot["open_positions"] == 1
    assert snapshot["bot_state"] == "running"
    assert snapshot["halted"] is True


def test_positions_from_rpc_treats_no_trades_as_empty():
    class EmptyBook:
        def _rpc_trade_status(self):
            raise RuntimeError("no active trade")

    assert positions_from_rpc(EmptyBook()) == []
    assert positions_from_rpc(None) == []

    class Book:
        def _rpc_trade_status(self):
            return [{"pair": "ETH/USDT", "stake_amount": 25, "is_open": True}]

    assert positions_from_rpc(Book()) == [{"pair": "ETH/USDT", "stake_amount": 25.0, "is_open": True}]


def test_risk_route_is_registered():
    assert install_api_extension() is True
    from freqtrade.rpc.api_server.api_v1 import router

    paths = [getattr(route, "path", "") for route in router.routes]
    assert "/trademate/risk" in paths
