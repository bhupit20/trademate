"""Optional exits for crypto strategies. The baseline does not inherit this.

Break-even and the ATR trail arm on one candle and move the stop on the next,
so the high that triggers them is not also the fill of the tighter stop.
Partials only reduce stake. ``max_entry_position_adjustment`` is 0, so the
position cannot be added to.
"""

from __future__ import annotations

from datetime import datetime

from pandas import DataFrame

from freqtrade.persistence import Trade
from freqtrade.strategy import stoploss_from_absolute

from .exits import advanced_stop, break_even_price, partial_stake
from .strategy_base import TradeMateBase


class TradeMateManaged(TradeMateBase):
    """Subclass hook. Not a strategy by itself, and not loaded as one."""

    use_break_even = False
    break_even_r = 1.0
    use_trail = False
    trail_atr_mult = 3.0
    trail_start_r = 1.0
    use_partial = False
    partial_r = 2.0
    partial_fraction = 0.5
    position_adjustment_enable = False
    max_entry_position_adjustment = 0
    stop_atr_mult = 2.5
    reward_mult = 4.0

    def order_filled(self, pair: str, trade: Trade, order, current_time: datetime, **kwargs) -> None:
        super().order_filled(pair, trade, order, current_time, **kwargs)
        stop = trade.get_custom_data("stop")
        if stop is None or trade.get_custom_data("initial_stop") is not None:
            return
        trade.set_custom_data("initial_stop", float(stop))
        trade.set_custom_data("peak", float(trade.open_rate))
        trade.set_custom_data("mark", float(trade.open_rate))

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
        del current_time, current_profit, after_fill, kwargs
        initial = self._initial_stop(pair, trade)
        if initial is None or current_rate <= 0:
            return None
        entry = float(trade.open_rate)
        current_stop = float(trade.get_custom_data("stop") or initial)
        previous_peak = float(trade.get_custom_data("peak") or entry)
        previous_mark = float(trade.get_custom_data("mark") or entry)
        atr = self._latest_atr(pair) if self.use_trail else None
        stop = advanced_stop(
            entry=entry,
            initial_stop=initial,
            current_stop=current_stop,
            peak=previous_peak,
            price=previous_mark,
            atr=atr,
            break_even_r=self.break_even_r if self.use_break_even else None,
            trail_atr=self.trail_atr_mult if self.use_trail else None,
            trail_start_r=self.trail_start_r if self.use_trail else None,
            fee_rate=self.risk_config.fee_rate,
            slippage=self.risk_config.slippage_rate,
        )
        trade.set_custom_data("initial_stop", initial)
        trade.set_custom_data("stop", stop)
        trade.set_custom_data("peak", max(previous_peak, float(current_rate)))
        trade.set_custom_data("mark", float(current_rate))
        ratio = stoploss_from_absolute(float(stop), current_rate, is_short=False)
        if ratio <= 0:
            # The stop is already through this price. A zero return is ignored,
            # so pin the stop just under the current price and let the bar exit.
            return 1e-4
        return ratio

    def adjust_trade_position(
        self,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        min_stake: float | None,
        max_stake: float,
        current_entry_rate: float,
        current_exit_rate: float,
        current_entry_profit: float,
        current_exit_profit: float,
        **kwargs,
    ) -> float | tuple[float | None, str | None] | None:
        del current_time, current_profit, max_stake, current_entry_rate, current_exit_rate
        del current_entry_profit, current_exit_profit, kwargs
        if not self.use_partial:
            return None
        if trade.get_custom_data("partial_done"):
            return None
        if int(getattr(trade, "nr_of_successful_exits", 0) or 0) > 0:
            return None
        initial = self._initial_stop(trade.pair, trade)
        if initial is None or current_rate <= 0:
            return None
        entry = float(trade.open_rate)
        stake = float(trade.stake_amount)
        reduction = partial_stake(
            stake,
            entry,
            initial,
            current_rate,
            self.partial_r,
            self.partial_fraction,
            False,
        )
        if reduction >= 0:
            return None
        if min_stake is not None and abs(reduction) < float(min_stake):
            return None
        current_stop = float(trade.get_custom_data("stop") or initial)
        locked = max(current_stop, break_even_price(entry, self.risk_config.fee_rate, self.risk_config.slippage_rate))
        trade.set_custom_data("stop", locked)
        trade.set_custom_data("partial_done", True)
        return reduction, "partial_2r"

    def _initial_stop(self, pair: str, trade: Trade) -> float | None:
        stored = trade.get_custom_data("initial_stop")
        if stored is not None:
            try:
                return float(stored)
            except (TypeError, ValueError):
                return None
        stop = trade.get_custom_data("stop")
        if stop is None:
            levels = self._pending.get(pair)
            if not levels:
                return None
            stop = levels[0]
        try:
            value = float(stop)
        except (TypeError, ValueError):
            return None
        trade.set_custom_data("initial_stop", value)
        if trade.get_custom_data("stop") is None:
            trade.set_custom_data("stop", value)
        return value

    def _latest_atr(self, pair: str) -> float | None:
        getter = getattr(getattr(self, "dp", None), "get_analyzed_dataframe", None)
        if not callable(getter):
            return None
        try:
            frame, _ = getter(pair, self.timeframe)
        except Exception:
            return None
        if frame is None or len(frame) == 0 or "atr" not in frame.columns:
            return None
        value = frame["atr"].iloc[-1]
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        if number != number or number <= 0:
            return None
        return number

    def _daily_frame(self, metadata: dict) -> DataFrame | None:
        getter = getattr(getattr(self, "dp", None), "get_pair_dataframe", None)
        if not callable(getter):
            return None
        pair = metadata.get("pair")
        if not pair:
            return None
        try:
            frame = getter(pair=pair, timeframe="1d")
        except Exception:
            return None
        if frame is None or len(frame) == 0:
            return None
        return frame

    def informative_pairs(self):
        whitelist = getattr(getattr(self, "dp", None), "current_whitelist", None)
        if not callable(whitelist):
            return []
        try:
            pairs = list(whitelist())
        except Exception:
            return []
        return [(pair, "1d") for pair in pairs]
