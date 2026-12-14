"""Local paper ledger. Fills are simulated from a price the caller supplies.

Charges are deducted from cash. Average price is the fill, not the charge.
One open position per symbol. MIS and CNC are both long-only.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from .costs import CostConfig


class MarketClosed(Exception):
    pass


@dataclass
class Position:
    trade_id: int
    symbol: str
    pair: str
    product: str
    quantity: int
    entry: float
    stop: float | None
    target: float | None
    opened_at: str
    costs_in: float
    atr: float | None = None
    initial_stop: float | None = None
    peak: float | None = None
    trail_atr: float | None = None
    trail_start_r: float | None = None
    break_even_r: float | None = None
    partial_r: float | None = None
    partial_fraction: float | None = None
    partial_done: bool = False


@dataclass
class ClosedTrade:
    trade_id: int
    symbol: str
    pair: str
    product: str
    quantity: int
    entry: float
    exit: float
    profit_abs: float
    profit_pct: float
    costs: float
    opened_at: str
    closed_at: str
    exit_reason: str
    stop: float | None


@dataclass
class RestingOrder:
    order_id: str
    symbol: str
    pair: str
    side: str
    product: str
    order_type: str
    quantity: int
    limit_price: float | None
    status: str
    filled: int
    average_price: float
    created_at: str
    is_open: bool
    stop: float | None = None
    target: float | None = None
    trade_id: int | None = None
    atr: float | None = None
    trail_atr: float | None = None
    trail_start_r: float | None = None
    break_even_r: float | None = None
    partial_r: float | None = None
    partial_fraction: float | None = None


@dataclass
class OrderRequest:
    symbol: str
    side: str
    product: str
    order_type: str
    quantity: int
    limit_price: float | None = None
    stop: float | None = None
    target: float | None = None
    atr: float | None = None
    trail_atr: float | None = None
    trail_start_r: float | None = None
    break_even_r: float | None = None
    partial_r: float | None = None
    partial_fraction: float | None = None


def _iso(now: datetime) -> str:
    return now.isoformat(timespec="seconds")


class PaperLedger:
    def __init__(
        self,
        starting_capital: float,
        costs: CostConfig,
        slippage: float,
        path: Path | None = None,
    ) -> None:
        if starting_capital <= 0:
            raise ValueError("starting capital must be positive")
        self.starting_capital = float(starting_capital)
        self.cash = float(starting_capital)
        self.costs = costs
        self.slippage = slippage
        self.path = path
        self.positions: dict[str, Position] = {}
        self.orders: list[RestingOrder] = []
        self.closed: list[ClosedTrade] = []
        self._next_trade = 1
        self._next_order = 1

    def notionals(self) -> dict[str, float]:
        return {pos.pair: pos.entry * pos.quantity for pos in self.positions.values()}

    def equity(self, prices: dict[str, float]) -> float:
        marked = 0.0
        for pos in self.positions.values():
            mark = prices.get(pos.symbol, pos.entry)
            marked += mark * pos.quantity
        return self.cash + marked

    def open_order_symbols(self) -> set[str]:
        return {order.symbol for order in self.orders if order.is_open}

    def positions_list(self) -> list[Position]:
        return list(self.positions.values())

    def submit(self, request: OrderRequest, phase: str, now: datetime, mark: float | None) -> RestingOrder:
        if phase in {"closed", "holiday"}:
            raise MarketClosed("Market is closed. NSE cash trades 09:15–15:30 IST.")
        if request.quantity < 1:
            raise ValueError("quantity must be at least 1 share")
        if phase == "preopen" or request.order_type.upper() == "LIMIT":
            return self._park(request, now)
        if phase != "regular":
            raise MarketClosed("Market is closed. NSE cash trades 09:15–15:30 IST.")
        if mark is None or mark <= 0:
            raise MarketClosed(f"No price for {request.symbol}.")
        if request.side.upper() == "BUY":
            return self._buy(request, mark, now)
        return self._sell_request(request, mark, now)

    def fill_resting(self, prices: dict[str, float], now: datetime) -> None:
        """Fill queued market orders and limits that the latest price has traded through."""
        for order in list(self.orders):
            if not order.is_open:
                continue
            mark = prices.get(order.symbol)
            if mark is None or mark <= 0:
                continue
            if order.order_type == "MARKET":
                self._fill_parked(order, mark, now)
                continue
            if order.limit_price is None:
                continue
            crossed = mark <= order.limit_price if order.side == "BUY" else mark >= order.limit_price
            if crossed:
                self._fill_parked(order, mark, now)

    def close_symbol(self, symbol: str, mark: float, now: datetime, reason: str) -> ClosedTrade | None:
        pos = self.positions.get(symbol)
        if pos is None:
            return None
        return self._sell(pos, mark, now, reason)

    def reduce_symbol(self, symbol: str, quantity: int, mark: float, now: datetime, reason: str) -> ClosedTrade | None:
        """Sell part of a paper position. The remainder stays open. Never sells the last share."""
        pos = self.positions.get(symbol)
        if pos is None or quantity < 1 or quantity >= pos.quantity:
            return None
        fill = mark * (1 - self.slippage)
        fraction = quantity / pos.quantity
        sold_costs = pos.costs_in * fraction
        turnover = fill * quantity
        bill = self.costs.breakdown(side="SELL", product=pos.product, turnover=turnover)
        self.cash += turnover - bill.total
        profit = (fill - pos.entry) * quantity - sold_costs - bill.total
        stake = pos.entry * quantity
        closed = ClosedTrade(
            trade_id=pos.trade_id,
            symbol=pos.symbol,
            pair=pos.pair,
            product=pos.product,
            quantity=quantity,
            entry=pos.entry,
            exit=fill,
            profit_abs=profit,
            profit_pct=(profit / stake * 100) if stake else 0.0,
            costs=sold_costs + bill.total,
            opened_at=pos.opened_at,
            closed_at=_iso(now),
            exit_reason=reason,
            stop=pos.stop,
        )
        pos.quantity -= quantity
        pos.costs_in -= sold_costs
        pos.partial_done = True
        self.closed.append(closed)
        self.save()
        return closed

    def _park(self, request: OrderRequest, now: datetime) -> RestingOrder:
        order = RestingOrder(
            order_id=str(self._next_order),
            symbol=request.symbol,
            pair=f"{request.symbol}/INR",
            side=request.side.upper(),
            product=request.product.upper(),
            order_type=request.order_type.upper(),
            quantity=request.quantity,
            limit_price=request.limit_price,
            status="open",
            filled=0,
            average_price=0.0,
            created_at=_iso(now),
            is_open=True,
            stop=request.stop,
            target=request.target,
            atr=request.atr,
            trail_atr=request.trail_atr,
            trail_start_r=request.trail_start_r,
            break_even_r=request.break_even_r,
            partial_r=request.partial_r,
            partial_fraction=request.partial_fraction,
        )
        self._next_order += 1
        self.orders.append(order)
        self.save()
        return order

    def _open_long(self, request: OrderRequest, mark: float, now: datetime) -> tuple[Position, float]:
        fill = mark * (1 + self.slippage)
        turnover = fill * request.quantity
        bill = self.costs.breakdown(side="BUY", product=request.product.upper(), turnover=turnover)
        needed = turnover + bill.total
        if needed > self.cash + 1e-6:
            raise ValueError("not enough paper cash")
        self.cash -= needed
        pos = Position(
            trade_id=self._next_trade,
            symbol=request.symbol,
            pair=f"{request.symbol}/INR",
            product=request.product.upper(),
            quantity=request.quantity,
            entry=fill,
            stop=request.stop,
            target=request.target,
            opened_at=_iso(now),
            costs_in=bill.total,
            atr=request.atr,
            initial_stop=request.stop,
            peak=fill,
            trail_atr=request.trail_atr,
            trail_start_r=request.trail_start_r,
            break_even_r=request.break_even_r,
            partial_r=request.partial_r,
            partial_fraction=request.partial_fraction,
            partial_done=False,
        )
        self._next_trade += 1
        self.positions[request.symbol] = pos
        return pos, fill

    def _buy(self, request: OrderRequest, mark: float, now: datetime) -> RestingOrder:
        pos, fill = self._open_long(request, mark, now)
        order = self._completed(request, fill, now, pos.trade_id)
        self.save()
        return order

    def _sell_request(self, request: OrderRequest, mark: float, now: datetime) -> RestingOrder:
        pos = self.positions.get(request.symbol)
        if pos is None:
            raise ValueError(f"{request.symbol} is not open")
        trade = self._sell(pos, mark, now, "sell")
        return self._completed(request, trade.exit, now, trade.trade_id)

    def _sell(self, pos: Position, mark: float, now: datetime, reason: str) -> ClosedTrade:
        fill = mark * (1 - self.slippage)
        turnover = fill * pos.quantity
        bill = self.costs.breakdown(side="SELL", product=pos.product, turnover=turnover)
        self.cash += turnover - bill.total
        profit = (fill - pos.entry) * pos.quantity - pos.costs_in - bill.total
        stake = pos.entry * pos.quantity
        closed = ClosedTrade(
            trade_id=pos.trade_id,
            symbol=pos.symbol,
            pair=pos.pair,
            product=pos.product,
            quantity=pos.quantity,
            entry=pos.entry,
            exit=fill,
            profit_abs=profit,
            profit_pct=(profit / stake * 100) if stake else 0.0,
            costs=pos.costs_in + bill.total,
            opened_at=pos.opened_at,
            closed_at=_iso(now),
            exit_reason=reason,
            stop=pos.stop,
        )
        del self.positions[pos.symbol]
        self.closed.append(closed)
        self.save()
        return closed

    def _fill_parked(self, order: RestingOrder, mark: float, now: datetime) -> None:
        request = OrderRequest(
            symbol=order.symbol,
            side=order.side,
            product=order.product,
            order_type="MARKET",
            quantity=order.quantity,
            stop=order.stop,
            target=order.target,
            atr=order.atr,
            trail_atr=order.trail_atr,
            trail_start_r=order.trail_start_r,
            break_even_r=order.break_even_r,
            partial_r=order.partial_r,
            partial_fraction=order.partial_fraction,
        )
        if order.side == "BUY":
            pos, fill = self._open_long(request, mark, now)
            order.trade_id = pos.trade_id
            order.average_price = fill
        else:
            closed = self.close_symbol(order.symbol, mark, now, "sell")
            if closed is None:
                order.status = "rejected"
                order.is_open = False
                self.save()
                return
            order.trade_id = closed.trade_id
            order.average_price = closed.exit
        order.status = "complete"
        order.is_open = False
        order.filled = order.quantity
        self.save()

    def _completed(self, request: OrderRequest, fill: float, now: datetime, trade_id: int) -> RestingOrder:
        order = RestingOrder(
            order_id=str(self._next_order),
            symbol=request.symbol,
            pair=f"{request.symbol}/INR",
            side=request.side.upper(),
            product=request.product.upper(),
            order_type=request.order_type.upper(),
            quantity=request.quantity,
            limit_price=request.limit_price,
            status="complete",
            filled=request.quantity,
            average_price=fill,
            created_at=_iso(now),
            is_open=False,
            stop=request.stop,
            target=request.target,
            trade_id=trade_id,
        )
        self._next_order += 1
        self.orders.append(order)
        return order

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "starting_capital": self.starting_capital,
            "cash": self.cash,
            "next_trade": self._next_trade,
            "next_order": self._next_order,
            "positions": [asdict(pos) for pos in self.positions.values()],
            "orders": [asdict(order) for order in self.orders],
            "closed": [asdict(trade) for trade in self.closed],
        }
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    @classmethod
    def load(cls, path: Path, costs: CostConfig, slippage: float, starting_capital: float) -> "PaperLedger":
        ledger = cls(starting_capital, costs, slippage, path)
        if not path.is_file():
            return ledger
        payload = json.loads(path.read_text(encoding="utf-8"))
        ledger.starting_capital = float(payload["starting_capital"])
        ledger.cash = float(payload["cash"])
        ledger._next_trade = int(payload["next_trade"])
        ledger._next_order = int(payload["next_order"])
        ledger.positions = {row["symbol"]: Position(**row) for row in payload.get("positions", [])}
        ledger.orders = [RestingOrder(**row) for row in payload.get("orders", [])]
        ledger.closed = [ClosedTrade(**row) for row in payload.get("closed", [])]
        return ledger
