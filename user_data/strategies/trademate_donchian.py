"""TradeMateDonchian. 4h Donchian breakout with a daily regime filter.

Not the default, and not a proven edge. Parameters are the textbook turtle
windows plus the same daily 200 EMA regime TradeMateTrendV2 already uses.
They were not searched on the 2025-2026 out-of-sample window.

There is no looser fallback. A 20-bar entry is already the short turtle
window. A 55-bar window would trade less, not more.

- Daily regime: close above the 200 EMA, and that EMA higher than 20 days ago.
- Entry: the 4h close crosses above the prior 20-bar high.
- Plan: stop 2.5 ATR (widened so 4R still clears 1:3 after costs), target 4R.
  A stop wider than 10% is skipped.
- Exits: break-even after 1R, then a 3 ATR trail from the prior peak. The
  stop never moves down. A close under the prior 10-bar low, or a failed
  daily regime, exits as well.
"""

from __future__ import annotations

import pandas as pd
from pandas import DataFrame

from trademate.exits import long_levels
from trademate.frame_ta import atr
from trademate.managed import TradeMateManaged


class TradeMateDonchian(TradeMateManaged):
    timeframe = "4h"
    startup_candle_count = 1800

    daily_ema = 200
    daily_slope_bars = 20
    entry_bars = 20
    exit_bars = 10
    atr_period = 14
    stop_atr_mult = 2.5
    reward_mult = 4.0
    use_break_even = True
    break_even_r = 1.0
    use_trail = True
    trail_atr_mult = 3.0
    trail_start_r = 1.0

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["atr"] = atr(dataframe, self.atr_period)
        dataframe["donchian_high"] = dataframe["high"].rolling(self.entry_bars).max().shift(1)
        dataframe["donchian_low"] = dataframe["low"].rolling(self.exit_bars).min().shift(1)
        daily = self._daily_frame(metadata)
        if daily is None or daily.empty or "date" not in dataframe.columns or len(daily) < self.daily_ema:
            dataframe["regime_ok_1d"] = False
            return dataframe
        informative = daily.copy()
        ema = informative["close"].ewm(span=self.daily_ema, adjust=False).mean()
        informative["regime_ok"] = (informative["close"] > ema) & (ema > ema.shift(self.daily_slope_bars))
        from freqtrade.strategy import merge_informative_pair

        merged = merge_informative_pair(dataframe, informative, self.timeframe, "1d", ffill=True, append_timeframe=True)
        if "regime_ok_1d" not in merged.columns:
            merged["regime_ok_1d"] = False
        return merged

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        del metadata
        regime = _flag(dataframe, "regime_ok_1d")
        crossed = (dataframe["close"] > dataframe["donchian_high"]) & (
            dataframe["close"].shift(1) <= dataframe["donchian_high"].shift(1)
        )
        dataframe.loc[
            regime & crossed & (dataframe["atr"] > 0) & (dataframe["volume"] > 0),
            "enter_long",
        ] = 1
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        del metadata
        regime = _flag(dataframe, "regime_ok_1d")
        dataframe.loc[(dataframe["close"] < dataframe["donchian_low"]) | ~regime, "exit_long"] = 1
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
