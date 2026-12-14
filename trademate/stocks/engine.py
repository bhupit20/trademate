"""Stock engine loop. Every entry goes through the shared Risk Engine.

Paper mode simulates fills from prices the market object supplies. It does
not ask Upstox for funds, positions, or orders. Live mode is constructed only
after preflight has seen a successful account call.
"""

from __future__ import annotations

import logging
import math
import threading
from datetime import datetime
from pathlib import Path

from trademate.risk_engine import RiskEngine

from .calendar import IST, MarketCalendar, Session
from .config import StocksConfig
from .ledger import MarketClosed, OrderRequest, PaperLedger
from .strategy import Candle, Proposal, TrendStrategy, load_strategy

_EPS = 1e-12
logger = logging.getLogger("trademate.stocks.engine")


def approve_entry(
    risk: RiskEngine,
    pair: str,
    entry: float,
    stop: float,
    target: float,
    open_positions: dict[str, float],
    max_stop_pct: float,
) -> tuple[int, str | None]:
    """Return a whole-share quantity, or a rejection reason."""
    if not (0 < stop < entry < target):
        return 0, "invalid levels"
    if (entry - stop) / entry > max_stop_pct + _EPS:
        return 0, f"stop is more than {max_stop_pct:.0%} away"
    decision = risk.evaluate_entry(pair, entry, stop, target, open_positions)
    if not decision.allowed:
        return 0, "; ".join(decision.reasons)
    quantity = int(math.floor(decision.quantity + 1e-9))
    while quantity > 0 and quantity * entry > decision.notional * 1.01:
        quantity -= 1
    if quantity < 1:
        return 0, "position too small for a whole share"
    return quantity, None


class StockEngine:
    def __init__(
        self,
        config: StocksConfig,
        account: PaperLedger,
        market,
        calendar: MarketCalendar,
        risk: RiskEngine,
        strategy: TrendStrategy | None = None,
        *,
        account_message: str = "",
        token_source: str = "",
        token_extended: bool | None = None,
        risk_path: Path | None = None,
    ) -> None:
        self.config = config
        self.account = account
        self.market = market
        self.calendar = calendar
        self.risk = risk
        self.strategy = strategy or load_strategy(config)
        self.account_message = account_message
        self.token_source = token_source
        self.token_extended = token_extended
        self.risk_path = risk_path
        self.state = config.initial_state
        self.prices: dict[str, float] = {}
        self.market_data = "offline"
        self.last_error = ""
        self.last_reject = ""
        self.session = calendar.status(datetime.now(IST))
        self.lock = threading.RLock()
        self.alerts = None
        self._alerts_ready = False
        self._halt_alerted = False

    def start(self) -> None:
        with self.lock:
            self.state = "running"

    def pause(self) -> None:
        with self.lock:
            self.state = "paused"

    def stop(self) -> None:
        with self.lock:
            self.state = "stopped"

    def step(self, now: datetime) -> None:
        with self.lock:
            self._step(now)

    def force_entry(
        self,
        symbol: str,
        now: datetime,
        stop: float | None = None,
        target: float | None = None,
        product: str | None = None,
    ) -> str | None:
        """Open one long for a paper test. Live is refused unless the flag is set.

        The strategy signal is skipped. The session clock and the Risk Engine
        are not. Returns an error string, or None when the order was accepted.
        """
        with self.lock:
            if not self.config.dry_run and not self.config.force_entry_enable:
                return (
                    "Force entry is refused in live mode. "
                    "Set force_entry_enable to true only for an intentional test."
                )
            symbol = symbol.upper()
            if symbol not in self.config.watchlist:
                return f"{symbol} is not on the watchlist."
            chosen = (product or self.config.product).upper()
            if chosen not in {"MIS", "CNC"}:
                return "product must be MIS or CNC"
            session = self.calendar.status(now)
            self.session = session
            if session.phase != "regular":
                return "Market is closed. NSE cash trades 09:15–15:30 IST."
            if session.square_off_mis and chosen == "MIS":
                return "MIS square-off has started. No new intraday entries."
            self._refresh_prices()
            self._mark_risk(now)
            if self.risk.halted:
                return self.risk.halt_reason
            price = self.prices.get(symbol)
            if price is None or price <= 0:
                return f"No price for {symbol}."
            fill = price * (1 + self.config.slippage_rate)
            if stop is None or target is None:
                distance = fill * 0.02
                stop = fill - distance
                target = fill + 4 * distance
            self.last_reject = ""
            self._enter(
                symbol,
                price,
                Proposal(float(stop), float(target)),
                now,
                session,
                self.account.notionals(),
                product=chosen,
            )
            if self.last_reject:
                return self.last_reject
            return None

    def force_exit(self, trade_id: str, now: datetime) -> str | None:
        with self.lock:
            session = self.calendar.status(now)
            self.session = session
            if session.phase != "regular":
                return "Market is closed. NSE cash trades 09:15–15:30 IST."
            self._refresh_prices()
            wanted = str(trade_id)
            positions = self.account.positions_list()
            if wanted == "all":
                symbols = [pos.symbol for pos in positions]
            else:
                symbols = [pos.symbol for pos in positions if str(pos.trade_id) == wanted]
            if not symbols:
                return "That position is not open."
            for symbol in symbols:
                mark = self.prices.get(symbol)
                if mark is None:
                    return f"No price for {symbol}."
                self._close(symbol, mark, now, "force_exit")
            return None

    def _step(self, now: datetime) -> None:
        session = self.calendar.status(now)
        self.session = session
        self._refresh_prices()
        self._mark_risk(now)
        if session.phase in {"closed", "holiday"}:
            return
        if session.phase == "preopen":
            return
        try:
            self.account.fill_resting(self.prices, now)
            if session.square_off_mis:
                self._flatten(product="MIS", now=now, reason="mis_square_off")
            if self.risk.halted:
                if not self._halt_alerted:
                    self._halt_alerted = True
                    from trademate.telegram import format_halt

                    self._emit(format_halt("stocks", self.risk.halt_reason, self.config.dry_run))
                self._flatten(product=None, now=now, reason="risk_halt")
                return
            self._halt_alerted = False
            if self.state == "stopped":
                return
            self._manage_exits(now)
            if self.state != "running":
                return
            if session.square_off_mis and self.config.product == "MIS":
                return
            self._entries(now, session)
        except Exception as exc:
            from .upstox import UpstoxError

            if isinstance(exc, UpstoxError):
                self._note_upstox_error(exc)
            else:
                self._note_error(str(exc))
                logger.warning("Stock loop failed: %s", exc)

    def _refresh_prices(self) -> None:
        from .upstox import UpstoxError

        try:
            got = self.market.ltp_symbols(list(self.config.watchlist))
        except UpstoxError as exc:
            self._note_upstox_error(exc)
            return
        except Exception as exc:
            self.market_data = "offline"
            self._note_error(str(exc))
            logger.warning("Market data failed: %s", exc)
            return
        if got:
            self.prices.update(got)
            self.market_data = "live"
            if not self.account_message:
                self.last_error = ""
        elif not self.prices:
            self.market_data = "offline"

    def _note_upstox_error(self, exc: object) -> None:
        from .upstox import UpstoxError

        if not isinstance(exc, UpstoxError):
            return
        self.market_data = "offline"
        self._note_error(str(exc))
        if exc.static_ip_blocked or exc.cloudflare_blocked:
            if self.account_message != str(exc):
                self.account_message = str(exc)
                logger.warning("%s", exc)
            return
        logger.warning("Upstox request failed: %s", exc)

    def _mark_risk(self, now: datetime) -> None:
        equity = self.account.equity(self.prices)
        if equity <= 0:
            self.last_error = "Equity is not positive, so the Risk Engine was not updated."
            return
        self.risk.update_equity(equity, now)
        if self.risk_path is not None:
            self.risk.save(self.risk_path)

    def _flatten(self, product: str | None, now: datetime, reason: str) -> None:
        for pos in list(self.account.positions_list()):
            if product is not None and pos.product != product:
                continue
            mark = self.prices.get(pos.symbol)
            if mark is None:
                self._note_error(f"No price to exit {pos.symbol}.")
                continue
            self._close(pos.symbol, mark, now, reason)

    def _manage_exits(self, now: datetime) -> None:
        for pos in list(self.account.positions_list()):
            mark = self.prices.get(pos.symbol)
            if mark is None:
                continue
            if pos.stop is not None and mark <= pos.stop:
                self._close(pos.symbol, mark, now, "stop")
                continue
            if pos.target is not None and mark >= pos.target:
                self._close(pos.symbol, mark, now, "target")
                continue
            if getattr(self.account, "save", None) is None:
                continue
            self._paper_partial(pos, mark, now)
            self._paper_ratchet(pos, mark)

    def _entries(self, now: datetime, session: Session) -> None:
        open_positions = self.account.notionals()
        busy = self.account.open_order_symbols()
        held = {pos.symbol for pos in self.account.positions_list()}
        for symbol in self.config.watchlist:
            if symbol in held or symbol in busy or f"{symbol}/INR" in open_positions:
                continue
            price = self.prices.get(symbol)
            if price is None or price <= 0:
                continue
            try:
                candles: list[Candle] = self.market.candles(symbol, self.config.timeframe, 200)
            except Exception:
                candles = []
            proposal = self.strategy.proposal(symbol, candles, price, now=now)
            if proposal is None:
                continue
            self._enter(symbol, price, proposal, now, session, open_positions)

    def _close(self, symbol: str, mark: float, now: datetime, reason: str) -> None:
        closed = self.account.close_symbol(symbol, mark, now, reason)
        if closed is None:
            return
        from trademate.pnl import Leg, stock_pnl
        from trademate.telegram import format_close

        report = stock_pnl(
            [Leg(closed.product, closed.quantity, closed.entry, closed.exit, closed.costs)]
        ).to_dict()
        kind = "stop" if reason == "stop" else "exit"
        self._emit(format_close("stocks", kind, closed.symbol, report, self.config.dry_run))

    def _note_error(self, message: str) -> None:
        if message and message != self.last_error:
            self.last_error = message
            from trademate.telegram import format_error

            self._emit(format_error("stocks", message))
        else:
            self.last_error = message

    def _emit(self, text: str) -> None:
        if not self._alerts_ready:
            self._alerts_ready = True
            if self.alerts is None:
                try:
                    from trademate.telegram import make_notifier

                    self.alerts = make_notifier().send
                except Exception:
                    self.alerts = None
        if self.alerts is None:
            return
        try:
            self.alerts(text)
        except Exception:
            logger.warning("Trade alert was not sent")

    def _enter(
        self,
        symbol: str,
        price: float,
        proposal: Proposal,
        now: datetime,
        session: Session,
        open_positions: dict[str, float],
        product: str | None = None,
    ) -> None:
        fill = price * (1 + self.config.slippage_rate)
        quantity, reason = approve_entry(
            self.risk,
            f"{symbol}/INR",
            fill,
            proposal.stop,
            proposal.target,
            open_positions,
            self.config.max_stop_pct,
        )
        if reason or quantity < 1:
            self.last_reject = f"{symbol}: {reason or 'rejected'}"
            return
        chosen = (product or self.config.product).upper()
        from trademate.telegram import entry_gate, format_entry

        gate = entry_gate(
            "stocks",
            symbol,
            fill * quantity,
            proposal.stop,
            proposal.target,
            chosen,
            now,
        )
        if gate == "cancel":
            self.last_reject = f"{symbol}: approval timed out"
            self._emit(f"TradeMate stocks APPROVAL\n{symbol} was cancelled. The approval timed out.")
            return
        if gate.startswith("hold"):
            approval_id = gate.split(":", 1)[1] if ":" in gate else ""
            message = f"{symbol}: waiting for /approve {approval_id}".rstrip()
            if self.last_reject != message:
                self._emit(
                    f"TradeMate stocks APPROVAL\n{symbol} notional {fill * quantity:.2f} is above the limit.\n"
                    f"Send /approve {approval_id}"
                )
            self.last_reject = message
            return
        try:
            self.account.submit(
                OrderRequest(
                    symbol=symbol,
                    side="BUY",
                    product=chosen,
                    order_type="MARKET",
                    quantity=quantity,
                    stop=proposal.stop,
                    target=proposal.target,
                    atr=proposal.atr,
                    trail_atr=proposal.trail_atr,
                    trail_start_r=proposal.trail_start_r,
                    break_even_r=proposal.break_even_r,
                    partial_r=proposal.partial_r,
                    partial_fraction=proposal.partial_fraction,
                ),
                session.phase,
                now,
                price,
            )
        except (MarketClosed, ValueError) as exc:
            self.last_reject = f"{symbol}: {exc}"
            return
        self.last_reject = ""
        open_positions[f"{symbol}/INR"] = fill * quantity
        self._emit(format_entry("stocks", symbol, quantity, fill, proposal.stop, proposal.target, self.config.dry_run))

    def _paper_partial(self, pos, mark: float, now: datetime) -> None:
        from trademate.exits import break_even_price, partial_shares

        reduce = getattr(self.account, "reduce_symbol", None)
        if not callable(reduce):
            return
        initial = pos.initial_stop if pos.initial_stop is not None else pos.stop
        if initial is None:
            return
        quantity = partial_shares(
            pos.quantity,
            pos.entry,
            float(initial),
            mark,
            pos.partial_r,
            pos.partial_fraction,
            bool(pos.partial_done),
        )
        if quantity < 1:
            return
        closed = reduce(pos.symbol, quantity, mark, now, "partial")
        if closed is None:
            return
        locked = break_even_price(pos.entry, self.config.risk.fee_rate, self.config.slippage_rate)
        if pos.stop is None or locked > pos.stop:
            pos.stop = locked
        pos.partial_done = True
        self.account.save()

    def _paper_ratchet(self, pos, mark: float) -> None:
        from trademate.exits import advanced_stop

        if pos.break_even_r is None and pos.trail_atr is None:
            return
        if pos.stop is None:
            return
        initial = float(pos.initial_stop if pos.initial_stop is not None else pos.stop)
        peak = max(float(pos.peak or pos.entry), mark)
        updated = advanced_stop(
            entry=pos.entry,
            initial_stop=initial,
            current_stop=float(pos.stop),
            peak=peak,
            price=mark,
            atr=pos.atr,
            break_even_r=pos.break_even_r,
            trail_atr=pos.trail_atr,
            trail_start_r=pos.trail_start_r,
            fee_rate=self.config.risk.fee_rate,
            slippage=self.config.slippage_rate,
        )
        changed = updated > float(pos.stop) + 1e-12 or pos.peak != peak
        pos.peak = peak
        pos.initial_stop = initial
        pos.stop = updated
        if changed:
            self.account.save()
