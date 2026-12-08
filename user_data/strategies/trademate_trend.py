"""Placeholder trend-following strategy used to exercise TradeMate end to end.

This is NOT a proven edge. It exists so the Risk Engine, sizing, stops and
backtesting pipeline can be tested. It must pass the backtest gate in the spec
before it is allowed anywhere near paper trading with real expectations.
"""

import pandas as pd
from pandas import DataFrame

from trademate.strategy_base import TradeMateBase


class TradeMateTrend(TradeMateBase):
    timeframe = "4h"
    startup_candle_count = 220

    trend_period = 200
    breakout_period = 20
    atr_period = 14
    stop_atr_mult = 2.0
    reward_mult = 3.6  # target = entry + reward_mult * stop distance (checked after costs)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        close = dataframe["close"]
        previous_close = close.shift(1)
        true_range = pd.concat(
            [
                dataframe["high"] - dataframe["low"],
                (dataframe["high"] - previous_close).abs(),
                (dataframe["low"] - previous_close).abs(),
            ],
            axis=1,
        ).max(axis=1)
        dataframe["ema_trend"] = close.ewm(span=self.trend_period, adjust=False).mean()
        dataframe["atr"] = true_range.ewm(alpha=1 / self.atr_period, adjust=False).mean()
        dataframe["breakout_high"] = dataframe["high"].rolling(self.breakout_period).max().shift(1)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe.loc[
            (dataframe["close"] > dataframe["ema_trend"])
            & (dataframe["close"] > dataframe["breakout_high"])
            & (dataframe["atr"] > 0)
            & (dataframe["volume"] > 0),
            "enter_long",
        ] = 1
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe.loc[dataframe["close"] < dataframe["ema_trend"], "exit_long"] = 1
        return dataframe

    def entry_levels(self, pair: str, rate: float, dataframe: DataFrame) -> tuple[float, float] | None:
        atr = dataframe["atr"].iloc[-1]
        if pd.isna(atr) or atr <= 0:
            return None
        stop = rate - self.stop_atr_mult * atr
        if stop <= 0:
            return None
        return stop, rate + self.reward_mult * (rate - stop)
