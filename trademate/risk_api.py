"""Expose Risk Engine state on the bot's REST API.

Stock endpoints report balances and trades. They do not report the day and
week baselines, the halt latch, or the configured caps. ``GET /api/v1/trademate/risk``
fills that in from ``trademate_risk`` plus the state file the strategy already saves.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Mapping

from .risk_engine import RiskConfig, RiskEngine

logger = logging.getLogger(__name__)

_INSTALLED = False


def positions_from_rpc(rpc: object | None) -> list[dict]:
    """Open trades as ``{pair, stake_amount, is_open}``. Empty when the bot has none."""
    if rpc is None or not hasattr(rpc, "_rpc_trade_status"):
        return []
    try:
        trades = rpc._rpc_trade_status()  # type: ignore[attr-defined]
    except Exception:
        logger.debug("No open trades for the risk snapshot", exc_info=True)
        return []
    positions: list[dict] = []
    for trade in trades or []:
        if not isinstance(trade, dict):
            continue
        positions.append(
            {
                "pair": trade.get("pair"),
                "stake_amount": float(trade.get("stake_amount") or 0),
                "is_open": bool(trade.get("is_open", True)),
            }
        )
    return positions


def build_risk_snapshot(
    config: Mapping,
    open_positions: list[Mapping],
    *,
    bot_state: str | None = None,
    state_path: Path | None = None,
) -> dict:
    """JSON-ready risk view. Safe to call with an empty state file."""
    raw = config.get("trademate_risk") if isinstance(config.get("trademate_risk"), dict) else {}
    error: str | None = None
    cfg: RiskConfig | None = None
    if not raw:
        error = "trademate_risk is not configured"
    else:
        try:
            cfg = RiskConfig(**dict(raw))
        except (TypeError, ValueError) as exc:
            error = f"trademate_risk is invalid: {exc}"

    path = state_path
    if path is None:
        userdir = Path(config.get("user_data_dir") or "user_data")
        path = userdir / "trademate" / "risk_state.json"

    state = None
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            state = loaded if isinstance(loaded, dict) else None
            if state is None:
                error = error or "risk state file is not an object"
        except (OSError, json.JSONDecodeError):
            error = error or "risk state file could not be read"

    deployed = 0.0
    open_count = 0
    for position in open_positions:
        if position.get("is_open", True) is False:
            continue
        open_count += 1
        try:
            deployed += float(position.get("stake_amount") or 0)
        except (TypeError, ValueError):
            continue

    equity = day_start = week_start = None
    daily_loss = weekly_loss = remaining = None
    halted = False
    halt_reason = ""
    day_key = week_key = None
    sizing = None
    if cfg is not None and state is not None:
        try:
            engine = RiskEngine.from_dict(cfg, state)
            equity = engine.equity
            day_start = engine.day_start_equity
            week_start = engine.week_start_equity
            daily_loss = engine.daily_loss_pct
            weekly_loss = engine.weekly_loss_pct
            remaining = engine.remaining_daily_budget()
            halted = engine.halted
            halt_reason = engine.halt_reason
            day_key = engine.day_key
            week_key = engine.week_key
            sizing = engine.sizing_equity()
        except (KeyError, TypeError, ValueError) as exc:
            error = error or f"risk state could not be read: {exc}"

    deployed_pct = (deployed / equity) if equity else None
    return {
        "active": cfg is not None,
        "state_found": state is not None and equity is not None,
        "halted": halted,
        "halt_reason": halt_reason,
        "bot_state": bot_state,
        "equity": equity,
        "sizing_equity": sizing,
        "day_start_equity": day_start,
        "week_start_equity": week_start,
        "daily_loss_pct": daily_loss,
        "weekly_loss_pct": weekly_loss,
        "daily_loss_limit_pct": cfg.max_daily_loss_pct if cfg else None,
        "weekly_loss_limit_pct": cfg.max_weekly_loss_pct if cfg else None,
        "deployed": deployed,
        "deployed_pct": deployed_pct,
        "max_deployed_pct": cfg.max_deployed_pct if cfg else None,
        "open_positions": open_count,
        "max_open_positions": cfg.max_open_positions if cfg else None,
        "max_asset_exposure_pct": cfg.max_asset_exposure_pct if cfg else None,
        "risk_per_trade_pct": cfg.risk_per_trade_pct if cfg else None,
        "min_reward_risk": cfg.min_reward_risk if cfg else None,
        "remaining_daily_budget": remaining,
        "max_capital_quote": cfg.max_capital_quote if cfg else None,
        "day_key": day_key,
        "week_key": week_key,
        "dry_run": config.get("dry_run", True) is not False,
        "stake_currency": config.get("stake_currency"),
        "error": error,
    }


def closed_trades_from_rpc(rpc: object | None) -> list[dict]:
    if rpc is None or not hasattr(rpc, "_rpc_trade_history"):
        return []
    try:
        payload = rpc._rpc_trade_history(500)  # type: ignore[attr-defined]
    except TypeError:
        try:
            payload = rpc._rpc_trade_history(500, 0)  # type: ignore[attr-defined]
        except Exception:
            return []
    except Exception:
        logger.debug("No trade history for the P&L snapshot", exc_info=True)
        return []
    if isinstance(payload, dict):
        trades = payload.get("trades") or []
    elif isinstance(payload, list):
        trades = payload
    else:
        trades = []
    return [trade for trade in trades if isinstance(trade, dict)]


def build_pnl_snapshot(config: Mapping, trades: list[Mapping]) -> dict:
    """Gross, fees, estimated slippage, VDA tax, TDS, and net for closed crypto trades."""
    from .pnl import crypto_pnl, legs_from_freqtrade

    raw = config.get("trademate_risk") if isinstance(config.get("trademate_risk"), dict) else {}
    try:
        fee_rate = float(raw.get("fee_rate", 0.001))
    except (TypeError, ValueError):
        fee_rate = 0.001
    try:
        slippage_rate = float(raw.get("slippage_rate", 0.0005))
    except (TypeError, ValueError):
        slippage_rate = 0.0005
    legs = legs_from_freqtrade(list(trades), slippage_rate=slippage_rate, fee_rate=fee_rate)
    currency = str(config.get("stake_currency") or "USDT")
    report = crypto_pnl(legs, currency=currency).to_dict()
    report["dry_run"] = config.get("dry_run", True) is not False
    return report


def install_api_extension() -> bool:
    """Attach the risk and P&L routes once. Failure must not stop the bot."""
    global _INSTALLED
    try:
        from fastapi import Depends
        from freqtrade.rpc.api_server.api_v1 import router
        from freqtrade.rpc.api_server.deps import get_config, get_rpc_optional
    except Exception:
        logger.warning("TradeMate risk route was not installed", exc_info=True)
        return False

    paths = {getattr(route, "path", None) for route in router.routes}
    if "/trademate/risk" not in paths:

        @router.get("/trademate/risk", tags=["Info"])
        def trademate_risk(config: dict = Depends(get_config), rpc=Depends(get_rpc_optional)):
            state = None
            if rpc is not None:
                try:
                    state = str(rpc._freqtrade.state)
                except Exception:
                    state = None
            return build_risk_snapshot(config, positions_from_rpc(rpc), bot_state=state)

    if "/trademate/pnl" not in paths:

        @router.get("/trademate/pnl", tags=["Info"])
        def trademate_pnl(config: dict = Depends(get_config), rpc=Depends(get_rpc_optional)):
            return build_pnl_snapshot(config, closed_trades_from_rpc(rpc))

    _INSTALLED = True
    return True
