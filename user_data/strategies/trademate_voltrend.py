"""TradeMateVolTrend. Trend entries only in a moderate volatility band.

Not the default, and not a proven edge. The Risk Engine still risks 0.5% of
equity per trade. The stop is 2 ATR, so the same risk budget buys fewer coins
when volatility is high. That is the volatility target. This class does not
change ``risk_per_trade_pct``.

The band, the 55 EMA, and the 2R partial are fixed. They were not searched
on 2025-2026. If the in-sample window has fewer than 15 trades, the
pre-declared fallback widens the band from 1.2%–6% to 0.8%–8%. ``vol_mode``
records which band is frozen. The fallback is about trade count, not profit.

- Entry: the 4h close crosses above the 55 EMA, and ATR/close is inside the band.
- Plan: stop 2 ATR, target 4R, skip a stop wider than 10%.
- Exits: sell half once the open reaches 2R and move the stop to break-even.
  The remainder trails at 2.5 ATR after 2R. A close back under the 55 EMA exits.
  The stop never moves down, and the position is never increased.
"""

from __future__ import annotations

from pandas import DataFrame

from trademate.exits import long_levels
from trademate.frame_ta import atr
from trademate.managed import TradeMateManaged


class TradeMateVolTrend(TradeMateManaged):
    timeframe = "4h"
    startup_candle_count = 100

    trend_ema = 55
    atr_period = 14
    vol_floor = 0.012
    vol_cap = 0.06
    stop_atr_mult = 2.0
    reward_mult = 4.0
    use_break_even = True
    break_even_r = 2.0
    use_trail = True
    trail_atr_mult = 2.5
    trail_start_r = 2.0
    use_partial = True
    partial_r = 2.0
    partial_fraction = 0.5
    position_adjustment_enable = True
    max_entry_position_adjustment = 0
    # "primary" is 1.2% to 6%. "wide" is 0.8% to 8%, the pre-declared
    # fallback if the primary band barely trades in-sample.
    vol_mode = "primary"

    def informative_pairs(self):
        return []

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        del metadata
        dataframe["atr"] = atr(dataframe, self.atr_period)
        dataframe["ema_trend"] = dataframe["close"].ewm(span=self.trend_ema, adjust=False).mean()
        dataframe["atr_pct"] = dataframe["atr"] / dataframe["close"]
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        del metadata
        floor, cap = _band(self.vol_mode, self.vol_floor, self.vol_cap)
        crossed = (dataframe["close"] > dataframe["ema_trend"]) & (
            dataframe["close"].shift(1) <= dataframe["ema_trend"].shift(1)
        )
        dataframe.loc[
            crossed
            & (dataframe["atr_pct"] >= floor)
            & (dataframe["atr_pct"] <= cap)
            & (dataframe["atr"] > 0)
            & (dataframe["volume"] > 0),
            "enter_long",
        ] = 1
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        del metadata
        dataframe.loc[dataframe["close"] < dataframe["ema_trend"], "exit_long"] = 1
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


def _band(mode: str, floor: float, cap: float) -> tuple[float, float]:
    if mode == "wide":
        return 0.008, 0.08
    return floor, cap
