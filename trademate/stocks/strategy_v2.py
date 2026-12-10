"""TradeMateStockTrendV2. Fewer NSE cash entries, same Risk Engine.

This does not replace ``TradeMateStockTrend``. It is not a proven edge.
Parameters are fixed: EMA 9/21 cross, EMA 50 trend, session VWAP, 1.5x
volume, and a target four times the stop. Nothing here widens a loss limit.

A long is proposed only when all of the following hold on a closed 15-minute
bar:

- The bar opens at or after 09:30 IST. The 09:15 bar is the first 15 minutes
  and is skipped. Timestamps are candle open times.
- For MIS, the bar opens before 15:00 IST, so the fill is not the square-off.
- EMA 9 has just crossed above EMA 21, the close and the live price are above
  the EMA 50, and both are above that session's VWAP.
- Volume is at least 1.5 times the average of the previous 20 bars.
- It is the first such bar for that symbol today.
- The planned target, on a risk-sized quantity, clears three times the
  estimated round trip in charges. The stop is at least as wide as the Risk
  Engine needs for 1:3 after costs, and never wider than 10%.
"""

from __future__ import annotations

from datetime import datetime

from trademate.risk_engine import RiskConfig

from .calendar import IST
from .costs import CostConfig
from .strategy import Candle, Proposal, ema

NAME = "TradeMateStockTrendV2"
PLACEHOLDER = True
OPEN_MINUTE = 9 * 60 + 30
MIS_LAST_ENTRY_MINUTE = 15 * 60
CHARGE_MULTIPLE = 3.0


def wilder_atr(candles: list[Candle], period: int) -> list[float]:
    if period < 1 or len(candles) < period:
        return [float("nan")] * len(candles)
    true_ranges: list[float] = []
    for index, candle in enumerate(candles):
        if index == 0:
            true_ranges.append(candle.high - candle.low)
            continue
        previous = candles[index - 1].close
        true_ranges.append(
            max(candle.high - candle.low, abs(candle.high - previous), abs(candle.low - previous))
        )
    values = [float("nan")] * len(candles)
    seed = sum(true_ranges[:period]) / period
    values[period - 1] = seed
    for index in range(period, len(true_ranges)):
        seed = (seed * (period - 1) + true_ranges[index]) / period
        values[index] = seed
    return values


def session_vwap(candles: list[Candle], index: int) -> float | None:
    if index < 0 or index >= len(candles):
        return None
    day = candles[index].time.astimezone(IST).date()
    price_volume = 0.0
    volume = 0.0
    cursor = index
    while cursor >= 0 and candles[cursor].time.astimezone(IST).date() == day:
        candle = candles[cursor]
        if candle.volume > 0:
            typical = (candle.high + candle.low + candle.close) / 3
            price_volume += typical * candle.volume
            volume += candle.volume
        cursor -= 1
    if volume <= 0:
        return None
    return price_volume / volume


def move_beats_charges(
    *,
    price: float,
    target: float,
    quantity: int,
    costs: CostConfig,
    product: str,
    multiple: float = CHARGE_MULTIPLE,
) -> bool:
    """True when the planned gain exceeds ``multiple`` times the round-trip charges."""
    if price <= 0 or target <= price or quantity < 1 or multiple <= 0:
        return False
    gross = (target - price) * quantity
    buy = costs.breakdown(side="BUY", product=product, turnover=price * quantity).total
    sell = costs.breakdown(side="SELL", product=product, turnover=target * quantity).total
    return gross > multiple * (buy + sell)


def sized_quantity(price: float, stop: float, risk: RiskConfig, equity: float) -> int:
    """Whole shares from the risk budget, capped by the exposure limits."""
    if price <= 0 or equity <= 0 or not (0 < stop < price):
        return 0
    loss = risk.loss_per_unit(price, stop)
    if loss <= 0:
        return 0
    quantity = int(equity * risk.risk_per_trade_pct / loss)
    room = min(risk.max_deployed_pct, risk.max_asset_exposure_pct) * equity
    if risk.max_capital_quote is not None:
        room = min(room, float(risk.max_capital_quote))
    capped = int(room / price)
    return max(0, min(quantity, capped))


class TrendStrategyV2:
    """Experimental stock strategy. The paper config still runs the v1 placeholder."""

    name = NAME
    placeholder = PLACEHOLDER

    def __init__(
        self,
        fast: int = 9,
        slow: int = 21,
        trend: int = 50,
        lookback: int = 5,
        volume_lookback: int = 20,
        volume_multiple: float = 1.5,
        atr_period: int = 14,
        atr_mult: float = 2.0,
        reward_mult: float = 4.0,
        max_stop_pct: float = 0.10,
        product: str = "MIS",
        costs: CostConfig | None = None,
        risk: RiskConfig | None = None,
        equity: float = 100_000.0,
    ) -> None:
        if fast >= slow or slow >= trend:
            raise ValueError("expected fast < slow < trend")
        self.fast = fast
        self.slow = slow
        self.trend = trend
        self.lookback = lookback
        self.volume_lookback = volume_lookback
        self.volume_multiple = volume_multiple
        self.atr_period = atr_period
        self.atr_mult = atr_mult
        self.reward_mult = reward_mult
        self.max_stop_pct = max_stop_pct
        self.product = product.upper()
        self.costs = costs or CostConfig()
        self.risk = risk or RiskConfig()
        self.equity = equity

    def proposal(
        self,
        symbol: str,
        candles: list[Candle],
        price: float,
        now: datetime | None = None,
    ) -> Proposal | None:
        del symbol
        if price <= 0 or len(candles) < self.trend + 2:
            return None
        signal = candles[-1].time.astimezone(IST)
        clock = (now or candles[-1].time).astimezone(IST)
        if signal.date() != clock.date():
            return None
        age = (clock - signal).total_seconds()
        if age < -60 or age > 20 * 60:
            return None
        if not self._session_allows(signal) or not self._session_allows(clock):
            return None
        fast = ema([candle.close for candle in candles], self.fast)
        slow = ema([candle.close for candle in candles], self.slow)
        trend = ema([candle.close for candle in candles], self.trend)
        atr = wilder_atr(candles, self.atr_period)
        last = len(candles) - 1
        today = signal.date()
        for index in range(last):
            if candles[index].time.astimezone(IST).date() != today:
                continue
            if self._setup(candles, index, fast, slow, trend):
                return None
        if not self._setup(candles, last, fast, slow, trend):
            return None
        vwap = session_vwap(candles, last)
        if vwap is None or price <= vwap or price <= trend[last]:
            return None
        return self._levels(candles, last, price, atr)

    def _session_allows(self, moment: datetime) -> bool:
        minutes = moment.hour * 60 + moment.minute
        if minutes < OPEN_MINUTE:
            return False
        if self.product == "MIS" and minutes >= MIS_LAST_ENTRY_MINUTE:
            return False
        return True

    def _setup(
        self,
        candles: list[Candle],
        index: int,
        fast: list[float],
        slow: list[float],
        trend: list[float],
    ) -> bool:
        if index < 1 or index < self.trend or index < self.volume_lookback:
            return False
        if not self._session_allows(candles[index].time.astimezone(IST)):
            return False
        close = candles[index].close
        crossed = fast[index - 1] <= slow[index - 1] and fast[index] > slow[index] and close > slow[index]
        if not crossed or close <= trend[index]:
            return False
        vwap = session_vwap(candles, index)
        if vwap is None or close <= vwap:
            return False
        prior = [candles[cursor].volume for cursor in range(index - self.volume_lookback, index)]
        average = sum(prior) / len(prior)
        if average <= 0 or candles[index].volume < self.volume_multiple * average:
            return False
        return True

    def _levels(self, candles: list[Candle], index: int, price: float, atr: list[float]) -> Proposal | None:
        window = candles[max(0, index - self.lookback + 1) : index + 1]
        recent_low = min(candle.low for candle in window)
        structural = price - recent_low
        bar_atr = atr[index]
        if bar_atr != bar_atr or bar_atr <= 0:  # NaN
            return None
        floor = self.risk.minimum_stop_distance(price, self.reward_mult)
        if floor == float("inf"):
            return None
        distance = max(self.atr_mult * bar_atr, structural, floor * 1.01)
        if distance <= 0 or distance / price > self.max_stop_pct:
            return None
        stop = price - distance
        target = price + self.reward_mult * distance
        if not (0 < stop < price < target):
            return None
        quantity = sized_quantity(price, stop, self.risk, self.equity)
        if quantity < 1:
            return None
        if not move_beats_charges(
            price=price,
            target=target,
            quantity=quantity,
            costs=self.costs,
            product=self.product,
        ):
            return None
        return Proposal(stop, target)
