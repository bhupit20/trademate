"""Placeholder trend strategy for NSE cash. It is not an edge.

A long is proposed when the fast EMA crosses above the slow EMA and the close
is above the slow EMA. The stop is the recent low, widened to at least 1% and
rejected when it is more than 10% away. The target is four times that
distance so the shared Risk Engine can still clear 1:3 after costs.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

NAME = "TradeMateStockTrend"
PLACEHOLDER = True
DESCRIPTION = (
    "Placeholder trend strategy for a configurable NSE watchlist. "
    "It is not a proven edge."
)


@dataclass(frozen=True)
class Candle:
    time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


@dataclass(frozen=True)
class Proposal:
    stop: float
    target: float
    # Optional exit plan. None keeps the original stop and target until one of them hits.
    atr: float | None = None
    trail_atr: float | None = None
    trail_start_r: float | None = None
    break_even_r: float | None = None
    partial_r: float | None = None
    partial_fraction: float | None = None


def ema(values: list[float], period: int) -> list[float]:
    if period < 1 or not values:
        return []
    k = 2 / (period + 1)
    acc = values[0]
    out = [acc]
    for value in values[1:]:
        acc = value * k + acc * (1 - k)
        out.append(acc)
    return out


def crossed_above(closes: list[float], fast: int, slow: int) -> bool:
    if len(closes) < slow + 1:
        return False
    fast_line = ema(closes, fast)
    slow_line = ema(closes, slow)
    return fast_line[-2] <= slow_line[-2] and fast_line[-1] > slow_line[-1] and closes[-1] > slow_line[-1]


def protective_levels(price: float, recent_low: float, max_stop_pct: float) -> Proposal | None:
    if price <= 0:
        return None
    distance = price - recent_low
    if distance <= price * 0.01:
        distance = price * 0.01
    if distance / price > max_stop_pct:
        return None
    stop = price - distance
    target = price + 4 * distance
    if not (0 < stop < price < target):
        return None
    return Proposal(stop, target)


class TrendStrategy:
    """Placeholder. Swap this class when a real stock strategy exists."""

    name = NAME
    placeholder = PLACEHOLDER

    def __init__(self, fast: int = 9, slow: int = 21, lookback: int = 5, max_stop_pct: float = 0.10) -> None:
        self.fast = fast
        self.slow = slow
        self.lookback = lookback
        self.max_stop_pct = max_stop_pct

    def proposal(
        self,
        symbol: str,
        candles: list[Candle],
        price: float,
        now: datetime | None = None,
    ) -> Proposal | None:
        del symbol, now
        closes = [candle.close for candle in candles]
        if not crossed_above(closes, self.fast, self.slow):
            return None
        window = candles[-self.lookback :]
        recent_low = min(candle.low for candle in window)
        return protective_levels(price, recent_low, self.max_stop_pct)


def load_strategy(config):
    """Build the strategy named on the stock config. Unknown names are refused."""
    name = getattr(config, "strategy", NAME)
    if name == "TradeMateStockTrendV2":
        from .strategy_v2 import TrendStrategyV2

        return TrendStrategyV2(
            fast=config.fast_ema,
            slow=config.slow_ema,
            max_stop_pct=config.max_stop_pct,
            product=config.product,
            costs=config.costs,
            risk=config.risk,
            equity=min(config.starting_capital, float(config.risk.max_capital_quote or config.starting_capital)),
        )
    if name in {"TradeMateStockDonchian", "TradeMateStockRange", "TradeMateStockMomentum"}:
        from .strategy_candidates import build_stock_strategy

        return build_stock_strategy(name, config)
    if name != NAME:
        known = "TradeMateStockTrend, TradeMateStockTrendV2, TradeMateStockDonchian, TradeMateStockRange, TradeMateStockMomentum"
        raise ValueError(f"Unknown stock strategy {name}. Use {known}.")
    return TrendStrategy(config.fast_ema, config.slow_ema, max_stop_pct=config.max_stop_pct)
