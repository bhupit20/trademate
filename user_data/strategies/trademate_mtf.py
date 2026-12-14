"""TradeMateMtfMomentum. Daily trend stack, 4h ADX, MACD cross.

Not the default, and not a proven edge. The EMA stack (50/200), ADX 20, and
MACD 12/26/9 are standard settings, not a search on 2025-2026.

If the in-sample window has fewer than 15 trades, the pre-declared fallback
lowers the ADX floor from 20 to 15. ``adx_min`` is the frozen value. The
fallback is about trade count, not out-of-sample profit.

- Daily regime: close above the 50 EMA, and the 50 EMA above the 200 EMA.
- Entry: 4h ADX at or above the floor, +DI above -DI, and the MACD line
  crossing above its signal.
- Plan: stop 2.5 ATR, target 4R, skip a stop wider than 10%.
- Exits: break-even after 1.5R, a 3 ATR trail after 2R, a MACD cross down,
  or a failed daily stack. The stop never moves down.
"""

from __future__ import annotations

import pandas as pd
from pandas import DataFrame

from trademate.exits import long_levels
from trademate.frame_ta import adx, atr, macd
from trademate.managed import TradeMateManaged


class TradeMateMtfMomentum(TradeMateManaged):
    timeframe = "4h"
    startup_candle_count = 1800

    daily_fast = 50
    daily_slow = 200
    adx_period = 14
    adx_min = 20.0
    atr_period = 14
    stop_atr_mult = 2.5
    reward_mult = 4.0
    use_break_even = True
    break_even_r = 1.5
    use_trail = True
    trail_atr_mult = 3.0
    trail_start_r = 2.0

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["atr"] = atr(dataframe, self.atr_period)
        adx_line, plus_di, minus_di = adx(dataframe, self.adx_period)
        dataframe["adx"] = adx_line
        dataframe["plus_di"] = plus_di
        dataframe["minus_di"] = minus_di
        line, signal = macd(dataframe["close"])
        dataframe["macd"] = line
        dataframe["macd_signal"] = signal
        daily = self._daily_frame(metadata)
        if daily is None or daily.empty or "date" not in dataframe.columns or len(daily) < self.daily_slow:
            dataframe["regime_ok_1d"] = False
            return dataframe
        informative = daily.copy()
        fast = informative["close"].ewm(span=self.daily_fast, adjust=False).mean()
        slow = informative["close"].ewm(span=self.daily_slow, adjust=False).mean()
        informative["regime_ok"] = (informative["close"] > fast) & (fast > slow)
        from freqtrade.strategy import merge_informative_pair

        merged = merge_informative_pair(dataframe, informative, self.timeframe, "1d", ffill=True, append_timeframe=True)
        if "regime_ok_1d" not in merged.columns:
            merged["regime_ok_1d"] = False
        return merged

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        del metadata
        regime = _flag(dataframe, "regime_ok_1d")
        crossed = (dataframe["macd"] > dataframe["macd_signal"]) & (
            dataframe["macd"].shift(1) <= dataframe["macd_signal"].shift(1)
        )
        dataframe.loc[
            regime
            & crossed
            & (dataframe["adx"] >= self.adx_min)
            & (dataframe["plus_di"] > dataframe["minus_di"])
            & (dataframe["atr"] > 0)
            & (dataframe["volume"] > 0),
            "enter_long",
        ] = 1
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        del metadata
        regime = _flag(dataframe, "regime_ok_1d")
        crossed_down = (dataframe["macd"] < dataframe["macd_signal"]) & (
            dataframe["macd"].shift(1) >= dataframe["macd_signal"].shift(1)
        )
        dataframe.loc[crossed_down | ~regime, "exit_long"] = 1
        return dataframe

    def entry_levels(self, pair: str, rate: float, dataframe: DataFrame) -> tuple[float, float] | None:
        del pair
        if rate <= 0 or "atr" not in dataframe.columns or len(dataframe) == 0:
            return None
        return long_levels(
            self.risk_config,
            rate,
            float(dataframe["atr"].iloc[-1]),
            self.stop_atr_mult,
            self.reward_mult,
            self.max_stop_pct,
        )


def _flag(dataframe: DataFrame, column: str) -> pd.Series:
    if column not in dataframe.columns:
        return pd.Series(False, index=dataframe.index)
    return dataframe[column].fillna(False).astype(bool)
