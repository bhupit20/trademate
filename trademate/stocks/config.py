"""Load the stock engine config. Secrets stay in the environment or a gitignored file."""

from __future__ import annotations

import json
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Mapping

from trademate.risk_engine import RiskConfig

from .costs import CostConfig

_RISK_FIELDS = {item.name for item in fields(RiskConfig)}
_COST_FIELDS = {item.name for item in fields(CostConfig)}


@dataclass
class ApiSettings:
    listen_ip: str = "127.0.0.1"
    listen_port: int = 8081
    username: str = "trademate"
    password: str = ""
    jwt_secret_key: str = ""


@dataclass
class StocksConfig:
    dry_run: bool = True
    stake_currency: str = "INR"
    starting_capital: float = 100_000.0
    timeframe: str = "15m"
    strategy: str = "TradeMateStockTrend"
    watchlist: tuple[str, ...] = ("RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK")
    product: str = "MIS"
    state_dir: str = "user_data/trademate/stocks"
    instruments_file: str = "config/instruments.nse.json"
    token_file: str = "config/upstox_token.json"
    loop_seconds: float = 5.0
    max_stop_pct: float = 0.10
    slippage_rate: float = 0.0005
    initial_state: str = "stopped"
    # Manual test orders. Paper mode allows them. Live mode refuses them
    # unless this is explicitly true. The Risk Engine still applies.
    force_entry_enable: bool = False
    fast_ema: int = 9
    slow_ema: int = 21
    preopen: str = "09:00"
    open_at: str = "09:15"
    close_at: str = "15:30"
    mis_square_off: str = "15:15"
    holidays_file: str = "config/nse_holidays.json"
    risk: RiskConfig = None  # type: ignore[assignment]
    costs: CostConfig = None  # type: ignore[assignment]
    api: ApiSettings = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        self.product = self.product.upper()
        if self.product not in {"MIS", "CNC"}:
            raise ValueError("product must be MIS or CNC")
        self.watchlist = tuple(str(symbol).upper() for symbol in self.watchlist)
        if self.risk is None:
            self.risk = RiskConfig(fee_rate=0.001, slippage_rate=self.slippage_rate, max_capital_quote=self.starting_capital)
        if self.costs is None:
            self.costs = CostConfig()
        if self.api is None:
            self.api = ApiSettings()
        if self.initial_state not in {"running", "paused", "stopped"}:
            raise ValueError("initial_state must be running, paused, or stopped")


def _pick(raw: Mapping, names: set[str]) -> dict:
    return {key: raw[key] for key in raw if key in names}


def load_config(path: str | Path, environ: Mapping[str, str] | None = None) -> StocksConfig:
    file = Path(path)
    payload = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("stock config must be a JSON object")
    env = environ or {}
    market = payload.get("market") if isinstance(payload.get("market"), dict) else {}
    api_raw = payload.get("api_server") if isinstance(payload.get("api_server"), dict) else {}
    risk_raw = payload.get("trademate_risk") if isinstance(payload.get("trademate_risk"), dict) else {}
    cost_raw = payload.get("costs") if isinstance(payload.get("costs"), dict) else {}
    watch = payload.get("watchlist")
    config = StocksConfig(
        dry_run=payload.get("dry_run", True) is not False,
        stake_currency=str(payload.get("stake_currency") or "INR"),
        starting_capital=float(payload.get("starting_capital") or 100_000),
        timeframe=str(payload.get("timeframe") or "15m"),
        strategy=str(payload.get("strategy") or "TradeMateStockTrend"),
        watchlist=tuple(watch) if watch else ("RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK"),
        product=str(payload.get("product") or "MIS"),
        state_dir=str(payload.get("state_dir") or "user_data/trademate/stocks"),
        instruments_file=str(payload.get("instruments_file") or "config/instruments.nse.json"),
        token_file=str(payload.get("token_file") or "config/upstox_token.json"),
        loop_seconds=float(payload.get("loop_seconds") or 5),
        max_stop_pct=float(payload.get("max_stop_pct") or 0.10),
        slippage_rate=float(payload.get("slippage_rate") if payload.get("slippage_rate") is not None else risk_raw.get("slippage_rate", 0.0005)),
        initial_state=str(payload.get("initial_state") or "stopped"),
        force_entry_enable=payload.get("force_entry_enable") is True,
        fast_ema=int(payload.get("fast_ema") or 9),
        slow_ema=int(payload.get("slow_ema") or 21),
        preopen=str(market.get("preopen") or "09:00"),
        open_at=str(market.get("open") or "09:15"),
        close_at=str(market.get("close") or "15:30"),
        mis_square_off=str(market.get("mis_square_off") or "15:15"),
        holidays_file=str(market.get("holidays_file") or "config/nse_holidays.json"),
        risk=RiskConfig(**_pick(risk_raw, _RISK_FIELDS)) if risk_raw else None,
        costs=CostConfig(**_pick(cost_raw, _COST_FIELDS)) if cost_raw else None,
        api=ApiSettings(
            listen_ip=str(api_raw.get("listen_ip") or "127.0.0.1"),
            listen_port=int(api_raw.get("listen_port") or 8081),
            username=str(api_raw.get("username") or "trademate"),
            password=str(api_raw.get("password") or ""),
            jwt_secret_key=str(api_raw.get("jwt_secret_key") or ""),
        ),
    )
    if env.get("TRADEMATE_STOCKS_API_PASSWORD"):
        config.api.password = env["TRADEMATE_STOCKS_API_PASSWORD"]
    if env.get("TRADEMATE_STOCKS_API_USERNAME"):
        config.api.username = env["TRADEMATE_STOCKS_API_USERNAME"]
    if env.get("TRADEMATE_STOCKS_JWT_SECRET"):
        config.api.jwt_secret_key = env["TRADEMATE_STOCKS_JWT_SECRET"]
    if env.get("UPSTOX_REDIRECT_URI"):
        payload_redirect = env["UPSTOX_REDIRECT_URI"]
        config.redirect_uri = payload_redirect  # type: ignore[attr-defined]
    else:
        config.redirect_uri = str(payload.get("redirect_uri") or "http://127.0.0.1:8082/callback")  # type: ignore[attr-defined]
    return config
