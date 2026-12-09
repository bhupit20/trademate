"""Walk historical candles through the placeholder strategy and the Risk Engine.

No network. Pass candles in, or a JSON file of Upstox rows or
``{time, open, high, low, close, volume}`` objects. Daily bars (midnight IST)
are traded. Intraday bars outside 09:15–15:30 are skipped, and MIS positions
are flattened at the square-off time.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path

from trademate.risk_engine import RiskEngine

from .calendar import IST
from .config import StocksConfig
from .costs import CostConfig
from .engine import approve_entry
from .market import parse_candles
from .strategy import Candle, TrendStrategy


@dataclass
class BacktestTrade:
    symbol: str
    quantity: int
    entry: float
    exit: float
    profit: float
    costs: float
    reason: str


@dataclass
class BacktestResult:
    symbol: str
    trades: list[BacktestTrade]
    starting_equity: float
    ending_equity: float

    @property
    def pnl(self) -> float:
        return self.ending_equity - self.starting_equity


def load_candle_file(path: Path) -> list[Candle]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload.get("candles", payload) if isinstance(payload, dict) else payload
    if rows and isinstance(rows[0], dict):
        candles = []
        for row in rows:
            moment = datetime.fromisoformat(str(row["time"]).replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=IST)
            candles.append(
                Candle(moment, float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"]), float(row.get("volume") or 0))
            )
        return candles
    return parse_candles(rows)


def run_backtest(
    candles: list[Candle],
    config: StocksConfig,
    symbol: str,
    strategy: TrendStrategy | None = None,
) -> BacktestResult:
    if len(candles) < 3:
        raise ValueError("backtest needs at least 3 candles")
    strategy = strategy or TrendStrategy(config.fast_ema, config.slow_ema, max_stop_pct=config.max_stop_pct)
    costs: CostConfig = config.costs
    risk = RiskEngine(config.risk, config.starting_capital, candles[0].time)
    cash = config.starting_capital
    position: dict | None = None
    trades: list[BacktestTrade] = []
    history: list[Candle] = []

    def mark_equity(price: float) -> float:
        if position is None:
            return cash
        return cash + price * position["quantity"]

    for index, candle in enumerate(candles):
        history.append(candle)
        risk.update_equity(mark_equity(candle.close), candle.time)
        if position is not None:
            exit_price, reason = _exit_on_bar(position, candle, config)
            if exit_price is not None:
                cash, trade = _close(position, exit_price, reason, costs, cash)
                trades.append(trade)
                position = None
                risk.update_equity(cash, candle.time)
        if position is not None or risk.halted:
            continue
        if index + 1 >= len(candles):
            continue
        if not _bar_allows_entry(candle, config):
            continue
        proposal = strategy.proposal(symbol, history, candle.close)
        if proposal is None:
            continue
        nxt = candles[index + 1]
        fill = nxt.open * (1 + config.slippage_rate)
        quantity, reason = approve_entry(
            risk,
            f"{symbol}/INR",
            fill,
            proposal.stop,
            proposal.target,
            {},
            config.max_stop_pct,
        )
        if reason or quantity < 1:
            continue
        turnover = fill * quantity
        bill = costs.breakdown(side="BUY", product=config.product, turnover=turnover)
        if turnover + bill.total > cash:
            continue
        cash -= turnover + bill.total
        position = {
            "symbol": symbol,
            "quantity": quantity,
            "entry": fill,
            "stop": proposal.stop,
            "target": proposal.target,
            "costs_in": bill.total,
            "product": config.product,
        }
    if position is not None:
        cash, trade = _close(position, candles[-1].close, "end_of_data", costs, cash)
        trades.append(trade)
    return BacktestResult(symbol, trades, config.starting_capital, cash)


def _bar_allows_entry(candle: Candle, config: StocksConfig) -> bool:
    local = candle.time.astimezone(IST)
    if local.hour == 0 and local.minute == 0:
        return True
    clock = local.timetz().replace(tzinfo=None)
    open_at = _hhmm(config.open_at)
    close_at = _hhmm(config.close_at)
    square = _hhmm(config.mis_square_off)
    if not (open_at <= clock < close_at):
        return False
    if config.product == "MIS" and clock >= square:
        return False
    return True


def _exit_on_bar(position: dict, candle: Candle, config: StocksConfig) -> tuple[float | None, str]:
    local = candle.time.astimezone(IST)
    intraday = not (local.hour == 0 and local.minute == 0)
    if intraday and config.product == "MIS":
        clock = local.timetz().replace(tzinfo=None)
        if clock >= _hhmm(config.mis_square_off):
            return candle.open, "mis_square_off"
    # A bar that trades through both levels is treated as a stop. That is the
    # conservative path when the tick order is unknown.
    if candle.low <= position["stop"]:
        return position["stop"], "stop"
    if candle.high >= position["target"]:
        return position["target"], "target"
    return None, ""


def _close(position: dict, raw_exit: float, reason: str, costs: CostConfig, cash: float) -> tuple[float, BacktestTrade]:
    fill = raw_exit
    turnover = fill * position["quantity"]
    bill = costs.breakdown(side="SELL", product=position.get("product", "MIS"), turnover=turnover)
    cash += turnover - bill.total
    profit = (fill - position["entry"]) * position["quantity"] - position["costs_in"] - bill.total
    trade = BacktestTrade(
        symbol=position.get("symbol", ""),
        quantity=position["quantity"],
        entry=position["entry"],
        exit=fill,
        profit=profit,
        costs=position["costs_in"] + bill.total,
        reason=reason,
    )
    return cash, trade


def _hhmm(value: str) -> time:
    hour, minute = value.split(":")
    return time(int(hour), int(minute))
