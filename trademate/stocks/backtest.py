"""Walk historical candles through a stock strategy and the Risk Engine.

No network. Pass candles in, or a JSON file of Upstox rows or
``{time, open, high, low, close, volume}`` objects. Daily bars (midnight IST)
are traded. Intraday bars outside 09:15–15:30 are skipped, and MIS positions
are flattened at the square-off time.

``run_backtest`` is one symbol. ``run_portfolio_backtest`` walks several
symbols through one shared cash balance and one Risk Engine, so the 50% cap,
the three-position limit and the daily and weekly halts apply to the book.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, time
from pathlib import Path

from trademate.risk_engine import RiskEngine

from .calendar import IST
from .config import StocksConfig
from .costs import CostConfig
from .engine import approve_entry
from .market import parse_candles
from .strategy import Candle, load_strategy


@dataclass
class BacktestTrade:
    symbol: str
    quantity: int
    entry: float
    exit: float
    profit: float
    costs: float
    reason: str
    opened_at: datetime | None = None
    closed_at: datetime | None = None


@dataclass
class BacktestResult:
    symbol: str
    trades: list[BacktestTrade]
    starting_equity: float
    ending_equity: float
    equity_curve: list[float] = field(default_factory=list)
    started_at: datetime | None = None
    ended_at: datetime | None = None

    @property
    def pnl(self) -> float:
        return self.ending_equity - self.starting_equity


def load_candle_file(path: Path) -> list[Candle]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict) and "candles" not in payload and payload and all(isinstance(value, list) for value in payload.values()):
        raise ValueError(f"{path} holds several symbols. Use load_candle_book.")
    rows = payload.get("candles", payload) if isinstance(payload, dict) else payload
    return _rows_to_candles(rows)


def load_candle_book(path: Path) -> dict[str, list[Candle]]:
    """Load one symbol, a ``{symbol: [candles]}`` object, or a directory of JSON files."""
    file = Path(path)
    if file.is_dir():
        book = {}
        for item in sorted(file.glob("*.json")):
            book[item.stem.upper()] = load_candle_file(item)
        if not book:
            raise ValueError(f"No candle JSON files in {file}")
        return book
    payload = json.loads(file.read_text(encoding="utf-8"))
    if isinstance(payload, dict) and "candles" not in payload and payload and all(isinstance(value, list) for value in payload.values()):
        return {symbol.upper(): _rows_to_candles(rows) for symbol, rows in payload.items()}
    return {file.stem.upper(): _rows_to_candles(payload.get("candles", payload) if isinstance(payload, dict) else payload)}


def performance(result: BacktestResult) -> dict:
    """Closed-trade and mark-to-market summary. Win rate is a fraction."""
    profits = [trade.profit for trade in result.trades]
    wins = [value for value in profits if value > 0]
    losses = [value for value in profits if value < 0]
    gross_win = sum(wins)
    gross_loss = -sum(losses)
    if gross_loss > 0:
        profit_factor = gross_win / gross_loss
    elif gross_win > 0:
        profit_factor = float("inf")
    else:
        profit_factor = 0.0
    curve = result.equity_curve or [result.starting_equity, result.ending_equity]
    peak = curve[0] if curve else result.starting_equity
    max_dd = 0.0
    for value in curve:
        if value > peak:
            peak = value
        if peak > 0:
            max_dd = max(max_dd, (peak - value) / peak)
    months = _months(result.started_at, result.ended_at)
    trades = len(result.trades)
    starting = result.starting_equity
    return {
        "trades": trades,
        "months": months,
        "trades_per_month": trades / months if months else 0.0,
        "win_rate": (len(wins) / trades) if trades else 0.0,
        "profit_pct": ((result.ending_equity - starting) / starting * 100) if starting else 0.0,
        "max_drawdown_pct": max_dd * 100,
        "profit_factor": profit_factor,
        "starting_equity": starting,
        "ending_equity": result.ending_equity,
        "fees": sum(trade.costs for trade in result.trades),
    }


def run_backtest(
    candles: list[Candle],
    config: StocksConfig,
    symbol: str,
    strategy=None,
) -> BacktestResult:
    if len(candles) < 3:
        raise ValueError("backtest needs at least 3 candles")
    strategy = strategy or load_strategy(config)
    costs: CostConfig = config.costs
    risk = RiskEngine(config.risk, config.starting_capital, candles[0].time)
    cash = config.starting_capital
    position: dict | None = None
    trades: list[BacktestTrade] = []
    history: list[Candle] = []
    equity_curve: list[float] = []

    def mark_equity(price: float) -> float:
        if position is None:
            return cash
        return cash + price * position["quantity"]

    for index, candle in enumerate(candles):
        history.append(candle)
        risk.update_equity(mark_equity(candle.close), candle.time)
        if position is not None:
            exit_price, reason = _exit_on_bar(position, candle, config, strategy, history)
            if exit_price is not None:
                cash, trade = _close(position, exit_price, reason, costs, cash, candle.time)
                trades.append(trade)
                position = None
                risk.update_equity(cash, candle.time)
            else:
                cash, partial = _partial_on_bar(position, candle, costs, cash)
                if partial is not None:
                    trades.append(partial)
                _ratchet(position, candle, config)
        if position is None and not risk.halted and index + 1 < len(candles) and _bar_allows_entry(candle, config):
            proposal = strategy.proposal(symbol, history, candle.close, now=candle.time)
            if proposal is not None:
                nxt = candles[index + 1]
                position = _try_open(symbol, nxt, proposal, costs, config, risk, cash)
                if position is not None:
                    cash = position.pop("cash")
        equity_curve.append(mark_equity(candle.close))
    if position is not None:
        cash, trade = _close(position, candles[-1].close, "end_of_data", costs, cash, candles[-1].time)
        trades.append(trade)
        equity_curve.append(cash)
    return BacktestResult(
        symbol,
        trades,
        config.starting_capital,
        cash,
        equity_curve,
        candles[0].time,
        candles[-1].time,
    )


def run_portfolio_backtest(
    candles_by_symbol: dict[str, list[Candle]],
    config: StocksConfig,
    strategy=None,
) -> BacktestResult:
    """One shared account. Symbols are processed exits-then-entries at each timestamp."""
    if not candles_by_symbol:
        raise ValueError("backtest needs at least one symbol")
    for symbol, candles in candles_by_symbol.items():
        if len(candles) < 3:
            raise ValueError(f"{symbol} needs at least 3 candles")
    strategy = strategy or load_strategy(config)
    costs: CostConfig = config.costs
    earliest = min(series[0].time for series in candles_by_symbol.values())
    latest = max(series[-1].time for series in candles_by_symbol.values())
    risk = RiskEngine(config.risk, config.starting_capital, earliest)
    cash = config.starting_capital
    positions: dict[str, dict] = {}
    trades: list[BacktestTrade] = []
    histories: dict[str, list[Candle]] = {symbol: [] for symbol in candles_by_symbol}
    last_price: dict[str, float] = {}
    equity_curve: list[float] = []
    watch_order = {symbol: index for index, symbol in enumerate(config.watchlist)}

    events: list[tuple[datetime, str, int]] = []
    for symbol, candles in candles_by_symbol.items():
        for index, candle in enumerate(candles):
            events.append((candle.time, symbol, index))
    events.sort(key=lambda item: (item[0], watch_order.get(item[1], 10_000), item[1]))

    def mark() -> float:
        total = cash
        for symbol, position in positions.items():
            total += last_price.get(symbol, position["entry"]) * position["quantity"]
        return total

    cursor = 0
    while cursor < len(events):
        moment = events[cursor][0]
        batch: list[tuple[datetime, str, int]] = []
        while cursor < len(events) and events[cursor][0] == moment:
            batch.append(events[cursor])
            cursor += 1
        for _, symbol, index in batch:
            candle = candles_by_symbol[symbol][index]
            histories[symbol].append(candle)
            last_price[symbol] = candle.close
        risk.update_equity(mark(), moment)
        for _, symbol, index in batch:
            position = positions.get(symbol)
            if position is None:
                continue
            candle = candles_by_symbol[symbol][index]
            exit_price, reason = _exit_on_bar(position, candle, config, strategy, histories[symbol])
            if exit_price is None:
                cash, partial = _partial_on_bar(position, candle, costs, cash)
                if partial is not None:
                    trades.append(partial)
                _ratchet(position, candle, config)
                continue
            cash, trade = _close(position, exit_price, reason, costs, cash, candle.time)
            trades.append(trade)
            del positions[symbol]
            last_price[symbol] = candle.close
        risk.update_equity(mark(), moment)
        if not risk.halted:
            for _, symbol, index in batch:
                if symbol in positions:
                    continue
                candles = candles_by_symbol[symbol]
                if index + 1 >= len(candles):
                    continue
                candle = candles[index]
                if not _bar_allows_entry(candle, config):
                    continue
                proposal = strategy.proposal(symbol, histories[symbol], candle.close, now=candle.time)
                if proposal is None:
                    continue
                opened = _try_open(symbol, candles[index + 1], proposal, costs, config, risk, cash, positions)
                if opened is None:
                    continue
                cash = opened.pop("cash")
                positions[symbol] = opened
                last_price[symbol] = candle.close
        equity_curve.append(mark())

    for symbol, position in list(positions.items()):
        last = candles_by_symbol[symbol][-1]
        cash, trade = _close(position, last.close, "end_of_data", costs, cash, last.time)
        trades.append(trade)
    equity_curve.append(cash)
    label = ",".join(sorted(candles_by_symbol))
    return BacktestResult(label, trades, config.starting_capital, cash, equity_curve, earliest, latest)


def _try_open(
    symbol: str,
    nxt: Candle,
    proposal,
    costs: CostConfig,
    config: StocksConfig,
    risk: RiskEngine,
    cash: float,
    positions: dict[str, dict] | None = None,
) -> dict | None:
    fill = nxt.open * (1 + config.slippage_rate)
    open_positions = {}
    if positions:
        open_positions = {f"{name}/INR": pos["entry"] * pos["quantity"] for name, pos in positions.items()}
    quantity, reason = approve_entry(
        risk,
        f"{symbol}/INR",
        fill,
        proposal.stop,
        proposal.target,
        open_positions,
        config.max_stop_pct,
    )
    if reason or quantity < 1:
        return None
    turnover = fill * quantity
    bill = costs.breakdown(side="BUY", product=config.product, turnover=turnover)
    if turnover + bill.total > cash:
        return None
    return {
        "symbol": symbol,
        "quantity": quantity,
        "entry": fill,
        "stop": proposal.stop,
        "target": proposal.target,
        "initial_stop": proposal.stop,
        "peak": fill,
        "atr": proposal.atr,
        "trail_atr": proposal.trail_atr,
        "trail_start_r": proposal.trail_start_r,
        "break_even_r": proposal.break_even_r,
        "partial_r": proposal.partial_r,
        "partial_fraction": proposal.partial_fraction,
        "partial_done": False,
        "costs_in": bill.total,
        "product": config.product,
        "opened_at": nxt.time,
        "cash": cash - turnover - bill.total,
    }


def _rows_to_candles(rows) -> list[Candle]:
    if rows and isinstance(rows[0], dict):
        candles = []
        for row in rows:
            moment = datetime.fromisoformat(str(row["time"]).replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=IST)
            candles.append(
                Candle(
                    moment,
                    float(row["open"]),
                    float(row["high"]),
                    float(row["low"]),
                    float(row["close"]),
                    float(row.get("volume") or 0),
                )
            )
        return candles
    return parse_candles(rows)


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


def _exit_on_bar(
    position: dict,
    candle: Candle,
    config: StocksConfig,
    strategy=None,
    history: list[Candle] | None = None,
) -> tuple[float | None, str]:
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
    hook = getattr(strategy, "exit_reason", None) if strategy is not None else None
    if callable(hook) and history is not None:
        reason = hook(history, position)
        if reason:
            return candle.close, str(reason)
    return None, ""


def _partial_on_bar(position: dict, candle: Candle, costs: CostConfig, cash: float) -> tuple[float, BacktestTrade | None]:
    from trademate.exits import break_even_price, partial_shares

    initial = float(position.get("initial_stop") or position["stop"])
    quantity = partial_shares(
        int(position["quantity"]),
        float(position["entry"]),
        initial,
        candle.high,
        position.get("partial_r"),
        position.get("partial_fraction"),
        bool(position.get("partial_done")),
    )
    if quantity < 1:
        return cash, None
    trigger = float(position["entry"]) + float(position["partial_r"]) * (float(position["entry"]) - initial)
    if candle.high < trigger:
        return cash, None
    fill = trigger
    fraction = quantity / position["quantity"]
    sold_costs = position["costs_in"] * fraction
    position["costs_in"] -= sold_costs
    position["quantity"] -= quantity
    position["partial_done"] = True
    turnover = fill * quantity
    bill = costs.breakdown(side="SELL", product=position.get("product", "MIS"), turnover=turnover)
    cash += turnover - bill.total
    profit = (fill - position["entry"]) * quantity - sold_costs - bill.total
    locked = break_even_price(float(position["entry"]), 0.0, 0.0)
    # The fee buffer is applied by the ratchet from the risk config. Locking at
    # entry here keeps the runner from giving the partial back before that runs.
    if locked > position["stop"]:
        position["stop"] = locked
    trade = BacktestTrade(
        symbol=position.get("symbol", ""),
        quantity=quantity,
        entry=position["entry"],
        exit=fill,
        profit=profit,
        costs=sold_costs + bill.total,
        reason="partial",
        opened_at=position.get("opened_at"),
        closed_at=candle.time,
    )
    return cash, trade


def _ratchet(position: dict, candle: Candle, config: StocksConfig) -> None:
    from trademate.exits import advanced_stop

    if position.get("break_even_r") is None and position.get("trail_atr") is None:
        return
    initial = float(position.get("initial_stop") or position["stop"])
    peak = max(float(position.get("peak") or position["entry"]), candle.high)
    position["peak"] = peak
    position["initial_stop"] = initial
    position["stop"] = advanced_stop(
        entry=float(position["entry"]),
        initial_stop=initial,
        current_stop=float(position["stop"]),
        peak=peak,
        price=candle.high,
        atr=position.get("atr"),
        break_even_r=position.get("break_even_r"),
        trail_atr=position.get("trail_atr"),
        trail_start_r=position.get("trail_start_r"),
        fee_rate=config.risk.fee_rate,
        slippage=config.slippage_rate,
    )


def _close(
    position: dict,
    raw_exit: float,
    reason: str,
    costs: CostConfig,
    cash: float,
    closed_at: datetime | None = None,
) -> tuple[float, BacktestTrade]:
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
        opened_at=position.get("opened_at"),
        closed_at=closed_at,
    )
    return cash, trade


def _hhmm(value: str) -> time:
    hour, minute = value.split(":")
    return time(int(hour), int(minute))


def _months(start: datetime | None, end: datetime | None) -> float:
    if start is None or end is None or end <= start:
        return 1 / 30.4375
    return max((end - start).total_seconds() / (30.4375 * 86400), 1 / 30.4375)
