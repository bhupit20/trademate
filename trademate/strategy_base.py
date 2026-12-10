"""Freqtrade base strategy that routes every entry through the TradeMate Risk Engine.

Subclasses provide indicators, entry/exit signals and ``entry_levels`` (the stop
and target prices for a proposed entry). Everything about sizing, exposure,
daily and weekly halts and the reward/risk filter lives in ``RiskEngine`` and
cannot be changed by a subclass at runtime.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pandas import DataFrame

from freqtrade.enums import RunMode
from freqtrade.persistence import Trade
from freqtrade.strategy import IStrategy, stoploss_from_absolute

from .preflight import PreflightReport, run_preflight
from .risk_api import install_api_extension
from .risk_engine import Decision, RiskConfig, RiskEngine

logger = logging.getLogger(__name__)

LIVE_MODES = (RunMode.LIVE, RunMode.DRY_RUN)


class TradeMateBase(IStrategy):
    INTERFACE_VERSION = 3
    can_short = False

    # ROI is disabled: exits come from the stop, the target and strategy signals.
    minimal_roi = {"0": 100}
    # Hard ceiling on loss per trade. Entries with a wider stop are rejected.
    stoploss = -0.10
    max_stop_pct = 0.10
    use_custom_stoploss = True
    process_only_new_candles = True
    use_exit_signal = True

    # Market exits so a risk halt flattens positions at once.
    order_types = {
        "entry": "limit",
        "exit": "market",
        "stoploss": "market",
        "stoploss_on_exchange": True,
        "stoploss_on_exchange_interval": 60,
    }

    def __init__(self, config: dict) -> None:
        super().__init__(config)
        risk_overrides = config.get("trademate_risk", {})
        self.risk_config = RiskConfig(**risk_overrides)
        self.state_path = Path(config.get("user_data_dir", "user_data")) / "trademate" / "risk_state.json"
        self._engine: RiskEngine | None = None
        self._pending: dict[str, tuple[float, float]] = {}
        self._live_gate: PreflightReport | None = None

    # ------------------------------------------------------- to be implemented

    def entry_levels(self, pair: str, rate: float, dataframe: DataFrame) -> tuple[float, float] | None:
        """Return (stop_price, target_price) for a long entry at ``rate``, or None."""
        raise NotImplementedError

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _utc(moment: datetime) -> datetime:
        return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)

    def _persist(self) -> bool:
        return self.dp.runmode in LIVE_MODES

    def _price(self, pair: str) -> float | None:
        try:
            if self._persist():
                return float(self.dp.ticker(pair)["last"])
            frame, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
            return float(frame["close"].iloc[-1]) if len(frame) else None
        except Exception:  # price lookups must never crash the bot loop
            logger.warning("TradeMate: no price for %s, using open rate", pair, exc_info=True)
            return None

    def _equity(self) -> float:
        """Free stake currency plus open positions at market value."""
        equity = float(self.wallets.get_free(self.config["stake_currency"]))
        for trade in Trade.get_open_trades():
            rate = self._price(trade.pair) or trade.open_rate
            equity += trade.stake_amount + trade.calc_profit(rate)
        return equity

    def _open_positions(self) -> dict[str, float]:
        return {trade.pair: float(trade.stake_amount) for trade in Trade.get_open_trades()}

    def _decide(self, pair: str, rate: float, entry_tag: str | None = None) -> Decision:
        if self._engine is None:
            return Decision(False, ("risk engine not ready",))
        frame, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        if entry_tag == "webhook":
            levels = self._webhook_levels(pair)
            if levels is None:
                return Decision(False, ("webhook stop and target are missing",))
        else:
            levels = self.entry_levels(pair, rate, frame) if len(frame) else None
            if levels is None:
                return Decision(False, ("no valid stop/target levels",))
        stop, target = levels
        if rate <= 0 or (rate - stop) / rate > self.max_stop_pct:
            return Decision(False, (f"stop is more than {self.max_stop_pct:.0%} away",))
        decision = self._engine.evaluate_entry(pair, rate, stop, target, self._open_positions())
        if decision.allowed:
            self._pending[pair] = (stop, target)
        return decision

    def _webhook_levels(self, pair: str) -> tuple[float, float] | None:
        path = Path(self.config.get("user_data_dir", "user_data")) / "trademate" / "webhook_levels.json"
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            row = payload.get(pair) if isinstance(payload, dict) else None
            if not isinstance(row, dict):
                return None
            stamped = row.get("ts")
            if stamped:
                moment = datetime.fromisoformat(str(stamped))
                if moment.tzinfo is None:
                    moment = moment.replace(tzinfo=timezone.utc)
                if datetime.now(timezone.utc) - moment > timedelta(minutes=15):
                    return None
            return float(row["stop"]), float(row["target"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _alert(self, text: str) -> None:
        if not self._persist():
            return
        try:
            notifier = getattr(self, "_notifier", None)
            if notifier is None:
                from .telegram import make_notifier

                notifier = make_notifier(freqtrade_config=self.config)
                self._notifier = notifier
            notifier.send(text)
        except Exception:
            logger.warning("Trade alert was not sent")

    def _error_text(self, message: str) -> str:
        from .telegram import format_error

        return format_error("crypto", message)

    def _alert_entry(self, trade: Trade) -> None:
        from .telegram import format_entry

        stop = trade.get_custom_data("stop")
        target = trade.get_custom_data("target")
        self._alert(
            format_entry(
                "crypto",
                trade.pair,
                trade.amount,
                trade.open_rate,
                stop,
                target,
                self.config.get("dry_run", True) is not False,
            )
        )

    def _alert_exit(self, trade: Trade) -> None:
        from .pnl import Leg, crypto_pnl
        from .telegram import format_close

        reason = str(getattr(trade, "exit_reason", "") or "")
        close_rate = float(getattr(trade, "close_rate", 0) or 0)
        amount = float(getattr(trade, "amount", 0) or 0)
        open_rate = float(getattr(trade, "open_rate", 0) or 0)
        report = None
        if amount > 0 and open_rate > 0 and close_rate > 0:
            fee = (open_rate + close_rate) * amount * self.risk_config.fee_rate
            slip = (open_rate + close_rate) * amount * self.risk_config.slippage_rate
            report = crypto_pnl([Leg("spot", amount, open_rate, close_rate, fee, slip)]).to_dict()
        kind = "stop" if "stop" in reason.lower() else "exit"
        self._alert(
            format_close(
                "crypto",
                kind,
                trade.pair,
                report,
                self.config.get("dry_run", True) is not False,
            )
        )

    # -------------------------------------------------------------- Freqtrade

    def _is_live_run(self) -> bool:
        if self.config.get("dry_run", True) is not False:
            return False
        return getattr(self.dp, "runmode", None) == RunMode.LIVE

    def _ensure_live_gate(self) -> None:
        """Run the live preflight once. A failure blocks new entries for this process."""
        if self._live_gate is not None or not self._is_live_run():
            return
        try:
            # Already inside a TradeMate strategy, so don't import it again.
            self._live_gate = run_preflight(
                dict(self.config),
                environ=os.environ,
                strategy_checker=lambda _cfg: (True, "ok"),
            )
        except Exception:
            logger.exception("TradeMate live preflight crashed")
            self._live_gate = PreflightReport(
                False, ("live preflight could not be completed",), ()
            )
        if not self._live_gate.ok:
            logger.critical(
                "TradeMate refused live entries: %s", "; ".join(self._live_gate.errors)
            )
            if not getattr(self, "_preflight_alerted", False):
                self._preflight_alerted = True
                self._alert(self._error_text("; ".join(self._live_gate.errors)))

    def _live_entries_blocked(self) -> bool:
        if not self._is_live_run():
            return False
        self._ensure_live_gate()
        return self._live_gate is None or not self._live_gate.ok

    def bot_loop_start(self, current_time: datetime, **kwargs) -> None:
        self._ensure_live_gate()
        now = self._utc(current_time)
        equity = self._equity()
        if equity <= 0:
            logger.error("TradeMate: equity is %s, risk engine not updated", equity)
            if not getattr(self, "_equity_alerted", False):
                self._equity_alerted = True
                self._alert(self._error_text("equity is not positive"))
            return
        self._equity_alerted = False
        if self._engine is None:
            if self._persist():
                self._engine = RiskEngine.load_or_create(self.risk_config, self.state_path, equity, now)
            else:
                self._engine = RiskEngine(self.risk_config, equity, now)
        else:
            was_halted = self._engine.halted
            self._engine.update_equity(equity, now)
            if self._engine.halted and not was_halted:
                logger.warning("TradeMate HALT: %s", self._engine.halt_reason)
                from .telegram import format_halt

                self._alert(
                    format_halt(
                        "crypto",
                        self._engine.halt_reason,
                        self.config.get("dry_run", True) is not False,
                    )
                )
        if self._persist():
            self._engine.save(self.state_path)

    def custom_stake_amount(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_stake: float,
        min_stake: float | None,
        max_stake: float,
        leverage: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:
        if self._live_entries_blocked():
            logger.info("TradeMate rejected %s: live preflight did not pass", pair)
            return 0.0
        decision = self._decide(pair, current_rate, entry_tag)
        if not decision.allowed:
            logger.info("TradeMate rejected %s: %s", pair, "; ".join(decision.reasons))
            return 0.0
        return min(decision.notional, max_stake)

    def confirm_trade_entry(
        self,
        pair: str,
        order_type: str,
        amount: float,
        rate: float,
        time_in_force: str,
        current_time: datetime,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> bool:
        if self._live_entries_blocked():
            logger.info("TradeMate blocked live entry %s: preflight did not pass", pair)
            return False
        decision = self._decide(pair, rate, entry_tag)
        if not decision.allowed:
            logger.info("TradeMate blocked entry %s: %s", pair, "; ".join(decision.reasons))
            return False
        # Freqtrade may round a stake up to the exchange minimum. Never accept a
        # larger position than the Risk Engine approved.
        if amount * rate > decision.notional * 1.01:
            logger.warning(
                "TradeMate blocked entry %s: order %.2f is larger than approved %.2f",
                pair,
                amount * rate,
                decision.notional,
            )
            return False
        if decision.allowed:
            from .telegram import entry_gate

            gate = entry_gate(
                "crypto",
                pair,
                decision.notional,
                self._pending.get(pair, (0.0, 0.0))[0],
                self._pending.get(pair, (0.0, 0.0))[1],
                None,
                self._utc(current_time),
            )
            if gate == "cancel":
                logger.info("TradeMate cancelled %s: approval timed out", pair)
                return False
            if gate.startswith("hold"):
                logger.info("TradeMate holding %s for %s", pair, gate)
                return False
        return True

    def order_filled(self, pair: str, trade: Trade, order, current_time: datetime, **kwargs) -> None:
        exiting = order.ft_order_side != trade.entry_side
        if exiting:
            self._alert_exit(trade)
            return
        if trade.get_custom_data("stop") is not None:
            return
        levels = self._pending.pop(pair, None)
        if levels:
            trade.set_custom_data("stop", levels[0])
            trade.set_custom_data("target", levels[1])
        self._alert_entry(trade)

    def custom_stoploss(
        self,
        pair: str,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        after_fill: bool,
        **kwargs,
    ) -> float | None:
        stop = trade.get_custom_data("stop")
        if stop is None:
            levels = self._pending.get(pair)
            if levels is None:
                return None
            stop = levels[0]
        return stoploss_from_absolute(float(stop), current_rate, is_short=False)

    def custom_exit(
        self,
        pair: str,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        **kwargs,
    ) -> str | bool | None:
        if self._engine is not None and self._engine.halted:
            return "risk_halt"
        target = trade.get_custom_data("target")
        if target is not None and current_rate >= float(target):
            return "target_hit"
        return None


# Register the risk route before the bot builds its API server. Strategy load
# happens first, so the route is already on the router when the server starts.
install_api_extension()
