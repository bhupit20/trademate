"""TradeMateTrendV2. 4h trend following with a daily regime filter.

The original ``TradeMateTrend`` is unchanged and stays the default. This is
not a proven edge. The parameters below are a small fixed set (a 200-day
EMA, a 20-day slope, Wilder's ADX 20 line, and a 20/50 EMA pullback). They
are not a search over the out-of-sample window.

Long only, and only when all of the following are true:

- Daily regime: the daily close is above its 200 EMA, and that EMA is higher
  than it was 20 daily bars ago.
- The 4h market is trending up: ADX(14) is at least 20 and +DI is above -DI.
- Entry: price is above the 50 EMA, and the close has just crossed back above
  the 20 EMA (a pullback in the trend, not a chase of a 20-bar high).
- Exit: the 4h close loses the 50 EMA, or the daily regime fails. The stop
  and the target still come from the Risk Engine.

The stop is 2.5 ATR, widened when it would otherwise fail the 1:3 test after
costs, and rejected when it would be more than 10% away. The target is four
times that distance. Nothing here changes the Risk Engine limits.
"""

from __future__ import annotations

import pandas as pd
from pandas import DataFrame

from trademate.strategy_base import TradeMateBase


class TradeMateTrendV2(TradeMateBase):
    timeframe = "4h"
    # 1800 bars of 4h is 300 days, enough for a 200-day EMA plus its slope.
    startup_candle_count = 1800

    daily_ema = 200
    daily_slope_bars = 20
    adx_period = 14
    adx_min = 20.0
    trend_ema = 50
    pullback_ema = 20
    breakout_period = 20
    atr_period = 14
    stop_atr_mult = 2.5
    reward_mult = 4.0
    # "pullback" is the strategy. "breakout" is the pre-declared fallback if
    # the pullback barely trades in-sample. It is not selected from out-of-sample
    # profit. See scripts/walkforward.py.
    entry_mode = "pullback"

    def informative_pairs(self):
        dp = getattr(self, "dp", None)
        whitelist = getattr(dp, "current_whitelist", None)
        if not callable(whitelist):
            return []
        try:
            pairs = list(whitelist())
        except Exception:
            return []
        return [(pair, "1d") for pair in pairs]

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = self._add_entry_indicators(dataframe)
        daily = self._daily_frame(metadata)
        if daily is None or daily.empty or "date" not in dataframe.columns:
            dataframe["regime_ok_1d"] = False
            dataframe["ema_200_1d"] = float("nan")
            return dataframe
        informative = self._add_daily_regime(daily)
        if len(informative) < self.daily_ema:
            dataframe["regime_ok_1d"] = False
            dataframe["ema_200_1d"] = float("nan")
            return dataframe
        from freqtrade.strategy import merge_informative_pair

        merged = merge_informative_pair(
            dataframe,
            informative,
            self.timeframe,
            "1d",
            ffill=True,
            append_timeframe=True,
        )
        if "regime_ok_1d" not in merged.columns:
            merged["regime_ok_1d"] = False
        return merged

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        regime = self._regime(dataframe)
        trending = (
            (dataframe["adx"] >= self.adx_min)
            & (dataframe["plus_di"] > dataframe["minus_di"])
            & (dataframe["close"] > dataframe["ema_trend"])
            & (dataframe["atr"] > 0)
            & (dataframe["volume"] > 0)
        )
        if self.entry_mode == "breakout":
            trigger = dataframe["close"] > dataframe["breakout_high"]
        else:
            trigger = (dataframe["close"] > dataframe["ema_pullback"]) & (
                dataframe["close"].shift(1) <= dataframe["ema_pullback"].shift(1)
            )
        dataframe.loc[regime & trending & trigger, "enter_long"] = 1
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        regime = self._regime(dataframe)
        dataframe.loc[(dataframe["close"] < dataframe["ema_trend"]) | ~regime, "exit_long"] = 1
        return dataframe

    def entry_levels(self, pair: str, rate: float, dataframe: DataFrame) -> tuple[float, float] | None:
        del pair
        if rate <= 0 or "atr" not in dataframe.columns or len(dataframe) == 0:
            return None
        atr = dataframe["atr"].iloc[-1]
        if pd.isna(atr) or float(atr) <= 0:
            return None
        floor = self.risk_config.minimum_stop_distance(rate, self.reward_mult)
        if floor == float("inf"):
            return None
        distance = max(self.stop_atr_mult * float(atr), floor * 1.01)
        if distance / rate > self.max_stop_pct:
            return None
        stop = rate - distance
        if stop <= 0:
            return None
        return stop, rate + self.reward_mult * distance

    def _add_entry_indicators(self, dataframe: DataFrame) -> DataFrame:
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
        adx, plus_di, minus_di = _adx(dataframe, self.adx_period)
        dataframe["ema_trend"] = close.ewm(span=self.trend_ema, adjust=False).mean()
        dataframe["ema_pullback"] = close.ewm(span=self.pullback_ema, adjust=False).mean()
        dataframe["atr"] = true_range.ewm(alpha=1 / self.atr_period, adjust=False).mean()
        dataframe["adx"] = adx
        dataframe["plus_di"] = plus_di
        dataframe["minus_di"] = minus_di
        dataframe["breakout_high"] = dataframe["high"].rolling(self.breakout_period).max().shift(1)
        return dataframe

    def _add_daily_regime(self, dataframe: DataFrame) -> DataFrame:
        out = dataframe.copy()
        ema = out["close"].ewm(span=self.daily_ema, adjust=False).mean()
        out["ema_200"] = ema
        out["regime_ok"] = (out["close"] > ema) & (ema > ema.shift(self.daily_slope_bars))
        return out

    def _daily_frame(self, metadata: dict) -> DataFrame | None:
        dp = getattr(self, "dp", None)
        getter = getattr(dp, "get_pair_dataframe", None)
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

    @staticmethod
    def _regime(dataframe: DataFrame) -> pd.Series:
        if "regime_ok_1d" not in dataframe.columns:
            return pd.Series(False, index=dataframe.index)
        return dataframe["regime_ok_1d"].fillna(False).astype(bool)


def _adx(dataframe: DataFrame, period: int) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Wilder-style ADX. A zero true range does not divide."""
    high = dataframe["high"]
    low = dataframe["low"]
    close = dataframe["close"]
    previous_close = close.shift(1)
    true_range = pd.concat(
        [
            high - low,
            (high - previous_close).abs(),
            (low - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)
    alpha = 1 / period
    smoothed_range = true_range.ewm(alpha=alpha, adjust=False).mean()
    atr = smoothed_range.where(smoothed_range > 0)
    plus_di = 100 * plus_dm.ewm(alpha=alpha, adjust=False).mean() / atr
    minus_di = 100 * minus_dm.ewm(alpha=alpha, adjust=False).mean() / atr
    directional_sum = plus_di + minus_di
    directional = directional_sum.where(directional_sum > 0)
    dx = 100 * (plus_di - minus_di).abs() / directional
    return dx.ewm(alpha=alpha, adjust=False).mean(), plus_di, minus_di
