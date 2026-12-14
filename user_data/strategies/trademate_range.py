"""TradeMateRange. RSI and Bollinger mean reversion when the 4h market is quiet.

Not the default, and not a proven edge. The bands, RSI, and ADX windows are
the usual textbook settings. They were not searched on 2025-2026.

The target is the upper band. It is not moved further out to satisfy 1:3.
If the band is too close, or the 1 ATR stop is wider than 10%, the entry is
skipped. Break-even after 1R is the only extra exit. A trail would cut the
reversion, so there is none, and there is no partial.

If the in-sample window has fewer than 15 trades, the pre-declared fallback
is RSI 40 and ADX below 25. That choice is about trade count, not profit,
and it is still not fit on the out-of-sample window. ``entry_mode`` records
which set is frozen. ``primary`` is the textbook set.

- Entry: the previous close was under the lower band, this close is back
  above it, RSI is oversold, and ADX is below the range ceiling.
- Exit: ADX reaches 30 (the range failed), the upper band, or the stop.
"""

from __future__ import annotations

import pandas as pd
from pandas import DataFrame

from trademate.exits import band_levels
from trademate.frame_ta import adx, atr, rsi
from trademate.managed import TradeMateManaged


class TradeMateRange(TradeMateManaged):
    timeframe = "4h"
    startup_candle_count = 100

    bb_period = 20
    bb_dev = 2.0
    rsi_period = 14
    rsi_entry = 30.0
    adx_period = 14
    adx_max = 20.0
    adx_exit = 30.0
    atr_period = 14
    stop_atr_mult = 1.0
    use_break_even = True
    break_even_r = 1.0
    # The textbook gate (RSI below 30, ADX below 20) produced one in-sample
    # trade on 2023-2024. The frozen choice is the pre-declared fallback:
    # RSI below 40 and ADX below 25. That switch used the trade count only.
    entry_mode = "loose"

    def informative_pairs(self):
        return []

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        del metadata
        close = dataframe["close"]
        mid = close.rolling(self.bb_period).mean()
        sigma = close.rolling(self.bb_period).std()
        dataframe["bb_mid"] = mid
        dataframe["bb_upper"] = mid + self.bb_dev * sigma
        dataframe["bb_lower"] = mid - self.bb_dev * sigma
        dataframe["rsi"] = rsi(close, self.rsi_period)
        adx_line, plus_di, minus_di = adx(dataframe, self.adx_period)
        dataframe["adx"] = adx_line
        dataframe["plus_di"] = plus_di
        dataframe["minus_di"] = minus_di
        dataframe["atr"] = atr(dataframe, self.atr_period)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        del metadata
        rsi_max, adx_ceiling = _thresholds(self.entry_mode, self.rsi_entry, self.adx_max)
        reclaim = (dataframe["close"].shift(1) < dataframe["bb_lower"].shift(1)) & (
            dataframe["close"] > dataframe["bb_lower"]
        )
        dataframe.loc[
            reclaim
            & (dataframe["rsi"] < rsi_max)
            & (dataframe["adx"] < adx_ceiling)
            & (dataframe["atr"] > 0)
            & (dataframe["volume"] > 0)
            & (dataframe["bb_upper"] > dataframe["close"]),
            "enter_long",
        ] = 1
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        del metadata
        dataframe.loc[dataframe["adx"] >= self.adx_exit, "exit_long"] = 1
        return dataframe

    def entry_levels(self, pair: str, rate: float, dataframe: DataFrame) -> tuple[float, float] | None:
        del pair
        if rate <= 0 or len(dataframe) == 0 or "atr" not in dataframe.columns or "bb_upper" not in dataframe.columns:
            return None
        upper = dataframe["bb_upper"].iloc[-1]
        if pd.isna(upper):
            return None
        return band_levels(
            self.risk_config,
            rate,
            float(dataframe["atr"].iloc[-1]),
            float(upper),
            self.stop_atr_mult,
            self.max_stop_pct,
        )


def _thresholds(mode: str, rsi_entry: float, adx_max: float) -> tuple[float, float]:
    if mode == "loose":
        return 40.0, 25.0
    return rsi_entry, adx_max
