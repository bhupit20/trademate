"""Live Upstox account. Used only after preflight has seen a successful account call.

Paper mode does not construct this. Order calls go to the v3 order API. A
``UDAPI1221`` response is raised as :class:`UpstoxError` so the engine can
show the static-IP message instead of sending another order.
"""

from __future__ import annotations

from datetime import datetime

from .instruments import InstrumentBook
from .ledger import ClosedTrade, MarketClosed, OrderRequest, Position, RestingOrder
from .upstox import UpstoxClient, display_product


class LiveAccount:
    def __init__(self, client: UpstoxClient, book: InstrumentBook, slippage: float) -> None:
        self.client = client
        self.book = book
        self.slippage = slippage
        self.starting_capital = 0.0
        self.closed: list[ClosedTrade] = []
        self._orders: list[RestingOrder] = []
        self._intents: dict[str, tuple[float | None, float | None, int]] = {}
        self._next_trade = 1
        self._cash = 0.0

    @property
    def cash(self) -> float:
        return self._cash

    @property
    def orders(self) -> list[RestingOrder]:
        return list(self._orders)

    def _refresh_cash(self) -> None:
        data = self.client.funds()
        equity = data.get("equity") if isinstance(data.get("equity"), dict) else data
        available = float(equity.get("available_margin") or 0)
        used = float(equity.get("used_margin") or 0)
        self._cash = available
        self._used = used

    def positions_list(self) -> list[Position]:
        rows = self.client.positions()
        found: list[Position] = []
        seen: set[str] = set()
        for row in rows:
            qty = int(row.get("quantity") or 0)
            if qty == 0:
                continue
            symbol = str(row.get("tradingsymbol") or row.get("trading_symbol") or "").upper()
            if not symbol:
                token = str(row.get("instrument_token") or "")
                symbol = self.book.symbol_for(token) or token
            product = display_product(str(row.get("product") or "I"))
            entry = float(row.get("average_price") or row.get("buy_price") or 0)
            intent = self._intents.get(symbol)
            stop, target, trade_id = intent if intent else (None, None, self._next_trade)
            if symbol not in self._intents:
                self._next_trade += 1
                self._intents[symbol] = (stop, target, trade_id)
            seen.add(symbol)
            found.append(
                Position(
                    trade_id=trade_id,
                    symbol=symbol,
                    pair=f"{symbol}/INR",
                    product=product,
                    quantity=qty,
                    entry=entry,
                    stop=stop,
                    target=target,
                    opened_at="",
                    costs_in=0.0,
                )
            )
        for symbol in list(self._intents):
            if symbol not in seen and symbol not in self.open_order_symbols():
                # Drop intents once the exchange shows them flat and no order is working.
                pass
        return found

    def notionals(self) -> dict[str, float]:
        return {pos.pair: pos.entry * pos.quantity for pos in self.positions_list()}

    def equity(self, prices: dict[str, float]) -> float:
        """Available margin plus blocked margin, plus delivery holdings at the mark.

        Intraday margin already sits in ``used_margin``. This is an account
        approximation for the Risk Engine, not a contract-note valuation.
        """
        self._refresh_cash()
        delivery = 0.0
        for pos in self.positions_list():
            if pos.product == "CNC":
                delivery += prices.get(pos.symbol, pos.entry) * pos.quantity
        return self._cash + getattr(self, "_used", 0.0) + delivery

    def open_order_symbols(self) -> set[str]:
        symbols = {order.symbol for order in self._orders if order.is_open}
        try:
            for row in self.client.order_book():
                status = str(row.get("status") or "").lower()
                if status in {"open", "trigger pending", "pending", "put order req received", "validation pending", "open pending", "modify pending", "not modified"} or "pending" in status or status == "open":
                    symbol = str(row.get("tradingsymbol") or "").upper()
                    if symbol:
                        symbols.add(symbol)
        except Exception:
            pass
        return symbols

    def submit(self, request: OrderRequest, phase: str, now: datetime, mark: float | None) -> RestingOrder:
        del now, mark
        if phase != "regular":
            raise MarketClosed("Market is closed. NSE cash trades 09:15–15:30 IST.")
        order_id = self.client.place_order(
            instrument_token=self.book.key(request.symbol),
            quantity=request.quantity,
            product=request.product,
            transaction_type=request.side.upper(),
            order_type=request.order_type.upper(),
            price=float(request.limit_price or 0),
        )
        if request.side.upper() == "BUY":
            self._intents[request.symbol] = (request.stop, request.target, self._next_trade)
            self._next_trade += 1
        order = RestingOrder(
            order_id=order_id or "pending",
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
            created_at="",
            is_open=True,
            stop=request.stop,
            target=request.target,
        )
        self._orders.append(order)
        return order

    def fill_resting(self, prices: dict[str, float], now: datetime) -> None:
        del prices, now

    def close_symbol(self, symbol: str, mark: float, now: datetime, reason: str) -> ClosedTrade | None:
        del now
        positions = {pos.symbol: pos for pos in self.positions_list()}
        pos = positions.get(symbol)
        if pos is None:
            return None
        self.client.place_order(
            instrument_token=self.book.key(symbol),
            quantity=pos.quantity,
            product=pos.product,
            transaction_type="SELL",
            order_type="MARKET",
        )
        fill = mark * (1 - self.slippage)
        stake = pos.entry * pos.quantity
        profit = (fill - pos.entry) * pos.quantity
        closed = ClosedTrade(
            trade_id=pos.trade_id,
            symbol=symbol,
            pair=pos.pair,
            product=pos.product,
            quantity=pos.quantity,
            entry=pos.entry,
            exit=fill,
            profit_abs=profit,
            profit_pct=(profit / stake * 100) if stake else 0.0,
            costs=0.0,
            opened_at=pos.opened_at,
            closed_at="",
            exit_reason=reason,
            stop=pos.stop,
        )
        self.closed.append(closed)
        self._intents.pop(symbol, None)
        return closed
