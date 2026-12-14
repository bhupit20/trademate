"""Opt-in NSE strategies. The paper default stays TradeMateStockTrend.

Parameters are textbook windows, not a search on the out-of-sample third of
the sample. Each one still has to clear 1:3 after costs and a 10% stop.
Stops only move up. A partial, when one is set, sells some shares and leaves
the rest.

Daily research bars are timestamped 10:00 IST so this session check accepts
them. A real 15-minute bar before 09:30, or an MIS bar at 15:00, is skipped.
"""

from __future__ import annotations

from datetime import datetime

from trademate.exits import band_levels, long_levels
from trademate.risk_engine import RiskConfig
from trademate.ta import adx, bollinger, rsi

from .calendar import IST
from .strategy import Candle, Proposal, ema
from .strategy_v2 import wilder_atr

DONCHIAN = "TradeMateStockDonchian"
RANGE = "TradeMateStockRange"
MOMENTUM = "TradeMateStockMomentum"


def session_allows(moment: datetime, product: str) -> bool:
    local = moment.astimezone(IST)
    if local.hour == 0 and local.minute == 0:
        return True
    minutes = local.hour * 60 + local.minute
    if minutes < 9 * 60 + 30 or minutes >= 15 * 60 + 30:
        return False
    if product.upper() == "MIS" and minutes >= 15 * 60:
        return False
    return True


def _ready(candles: list[Candle], price: float, need: int, product: str) -> bool:
    if price <= 0 or len(candles) < need:
        return False
    return session_allows(candles[-1].time, product)


class StockDonchian:
    """20-bar high breakout above the 50 EMA. Break-even after 1R, then a 3 ATR trail."""

    name = DONCHIAN
    placeholder = True
    entry_bars = 20
    trend_bars = 50
    atr_period = 14
    stop_mult = 2.5
    reward_mult = 4.0

    def __init__(self, max_stop_pct: float = 0.10, product: str = "MIS", risk: RiskConfig | None = None) -> None:
        self.max_stop_pct = max_stop_pct
        self.product = product.upper()
        self.risk = risk or RiskConfig()

    def proposal(self, symbol: str, candles: list[Candle], price: float, now: datetime | None = None) -> Proposal | None:
        del symbol, now
        need = max(self.entry_bars + 2, self.trend_bars + 1, self.atr_period + 1)
        if not _ready(candles, price, need, self.product):
            return None
        prior = max(candle.high for candle in candles[-self.entry_bars - 1 : -1])
        earlier = max(candle.high for candle in candles[-self.entry_bars - 2 : -2])
        if not (candles[-1].close > prior and candles[-2].close <= earlier):
            return None
        closes = [candle.close for candle in candles]
        trend = ema(closes, self.trend_bars)
        if closes[-1] <= trend[-1]:
            return None
        return _atr_plan(
            candles,
            price,
            self.atr_period,
            self.stop_mult,
            self.reward_mult,
            self.max_stop_pct,
            self.risk,
            break_even_r=1.0,
            trail_atr=3.0,
            trail_start_r=1.0,
        )

    def exit_reason(self, candles: list[Candle], position: dict) -> str | None:
        del position
        if len(candles) < self.trend_bars:
            return None
        closes = [candle.close for candle in candles]
        trend = ema(closes, self.trend_bars)
        if closes[-1] < trend[-1]:
            return "trend_break"
        return None


class StockRange:
    """Buy a reclaim of the lower band when ADX is quiet. Target is the upper band."""

    name = RANGE
    placeholder = True
    bb_period = 20
    bb_dev = 2.0
    rsi_period = 14
    rsi_entry = 30.0
    adx_period = 14
    adx_max = 20.0
    adx_exit = 30.0
    atr_period = 14
    stop_mult = 1.0
    # The textbook set (RSI 30, ADX below 20) produced no in-sample trades on
    # the Yahoo daily book, so the frozen choice is the pre-declared fallback:
    # RSI 40 and ADX below 25. That switch used the in-sample trade count only.
    entry_mode = "loose"

    def __init__(self, max_stop_pct: float = 0.10, product: str = "MIS", risk: RiskConfig | None = None) -> None:
        self.max_stop_pct = max_stop_pct
        self.product = product.upper()
        self.risk = risk or RiskConfig()

    def proposal(self, symbol: str, candles: list[Candle], price: float, now: datetime | None = None) -> Proposal | None:
        del symbol, now
        need = max(self.bb_period + 2, self.adx_period + 2, self.atr_period + 1)
        if not _ready(candles, price, need, self.product):
            return None
        closes = [candle.close for candle in candles]
        _, upper, lower = bollinger(closes, self.bb_period, self.bb_dev)
        momentum = rsi(closes, self.rsi_period)
        strength, plus, minus = adx(
            [candle.high for candle in candles],
            [candle.low for candle in candles],
            closes,
            self.adx_period,
        )
        rsi_max, adx_ceiling = (40.0, 25.0) if self.entry_mode == "loose" else (self.rsi_entry, self.adx_max)
        if not _finite(lower[-2]) or not _finite(lower[-1]) or not _finite(upper[-1]):
            return None
        if not (closes[-2] < lower[-2] and closes[-1] > lower[-1]):
            return None
        if not _finite(momentum[-1]) or momentum[-1] >= rsi_max:
            return None
        if not _finite(strength[-1]) or strength[-1] >= adx_ceiling:
            return None
        del plus, minus
        bar_atr = wilder_atr(candles, self.atr_period)[-1]
        levels = band_levels(self.risk, price, bar_atr, upper[-1], self.stop_mult, self.max_stop_pct)
        if levels is None:
            return None
        stop, target = levels
        return Proposal(stop, target, atr=bar_atr, break_even_r=1.0)

    def exit_reason(self, candles: list[Candle], position: dict) -> str | None:
        del position
        if len(candles) <= self.adx_period:
            return None
        strength, _, _ = adx(
            [candle.high for candle in candles],
            [candle.low for candle in candles],
            [candle.close for candle in candles],
            self.adx_period,
        )
        if _finite(strength[-1]) and strength[-1] >= self.adx_exit:
            return "range_failed"
        return None


class StockMomentum:
    """Close crosses above the 20 EMA while that average is above the 50 and ADX agrees.

    Half the shares are sold at 2R. The stop then sits at break-even, and the
    rest trails.
    """

    name = MOMENTUM
    placeholder = True
    fast = 20
    slow = 50
    adx_period = 14
    adx_min = 20.0
    atr_period = 14
    stop_mult = 2.0
    reward_mult = 4.0

    def __init__(self, max_stop_pct: float = 0.10, product: str = "MIS", risk: RiskConfig | None = None) -> None:
        self.max_stop_pct = max_stop_pct
        self.product = product.upper()
        self.risk = risk or RiskConfig()

    def proposal(self, symbol: str, candles: list[Candle], price: float, now: datetime | None = None) -> Proposal | None:
        del symbol, now
        need = max(self.slow + 2, self.adx_period + 2, self.atr_period + 1)
        if not _ready(candles, price, need, self.product):
            return None
        closes = [candle.close for candle in candles]
        fast = ema(closes, self.fast)
        slow = ema(closes, self.slow)
        crossed = closes[-2] <= fast[-2] and closes[-1] > fast[-1] and fast[-1] > slow[-1]
        if not crossed:
            return None
        strength, plus, minus = adx(
            [candle.high for candle in candles],
            [candle.low for candle in candles],
            closes,
            self.adx_period,
        )
        if not _finite(strength[-1]) or strength[-1] < self.adx_min or not (plus[-1] > minus[-1]):
            return None
        return _atr_plan(
            candles,
            price,
            self.atr_period,
            self.stop_mult,
            self.reward_mult,
            self.max_stop_pct,
            self.risk,
            break_even_r=1.5,
            trail_atr=3.0,
            trail_start_r=1.0,
            partial_r=2.0,
            partial_fraction=0.5,
        )

    def exit_reason(self, candles: list[Candle], position: dict) -> str | None:
        del position
        if len(candles) < self.slow:
            return None
        closes = [candle.close for candle in candles]
        slow = ema(closes, self.slow)
        if closes[-1] < slow[-1]:
            return "trend_break"
        return None


def build_stock_strategy(name: str, config):
    common = {
        "max_stop_pct": config.max_stop_pct,
        "product": config.product,
        "risk": config.risk,
    }
    if name == DONCHIAN:
        return StockDonchian(**common)
    if name == RANGE:
        return StockRange(**common)
    if name == MOMENTUM:
        return StockMomentum(**common)
    raise ValueError(name)


def _atr_plan(
    candles: list[Candle],
    price: float,
    period: int,
    stop_mult: float,
    reward_mult: float,
    max_stop_pct: float,
    risk: RiskConfig,
    **plan: float,
) -> Proposal | None:
    bar_atr = wilder_atr(candles, period)[-1]
    levels = long_levels(risk, price, bar_atr, stop_mult, reward_mult, max_stop_pct)
    if levels is None:
        return None
    stop, target = levels
    return Proposal(stop, target, atr=float(bar_atr), **plan)


def _finite(value: float) -> bool:
    return value == value and value not in (float("inf"), float("-inf"))
