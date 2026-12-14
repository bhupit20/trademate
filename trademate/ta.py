"""List indicators for the stock strategies. No pandas, no network.

The crypto strategies keep the pandas formulas already used by TradeMateTrend.
These list versions are for the stock engine, which stores candles as objects.
"""

from __future__ import annotations

import math


def _nan_list(size: int) -> list[float]:
    return [math.nan] * size


def rsi(values: list[float], period: int) -> list[float]:
    """Wilder-style RSI via an exponential average. Early bars are NaN."""
    size = len(values)
    if period < 1 or size == 0:
        return []
    out = _nan_list(size)
    if size < period + 1:
        return out
    alpha = 1 / period
    avg_gain = 0.0
    avg_loss = 0.0
    for index in range(1, size):
        delta = values[index] - values[index - 1]
        gain = delta if delta > 0 else 0.0
        loss = -delta if delta < 0 else 0.0
        if index == 1:
            avg_gain = gain
            avg_loss = loss
        else:
            avg_gain = alpha * gain + (1 - alpha) * avg_gain
            avg_loss = alpha * loss + (1 - alpha) * avg_loss
        if index < period:
            continue
        if avg_loss == 0:
            out[index] = 100.0
        else:
            rs = avg_gain / avg_loss
            out[index] = 100 - (100 / (1 + rs))
    return out


def bollinger(values: list[float], period: int, deviations: float) -> tuple[list[float], list[float], list[float]]:
    """Middle, upper, and lower bands. Standard deviation uses sample ddof=1."""
    size = len(values)
    middle = _nan_list(size)
    upper = _nan_list(size)
    lower = _nan_list(size)
    if period < 2 or deviations <= 0:
        return middle, upper, lower
    for index in range(period - 1, size):
        window = values[index - period + 1 : index + 1]
        mean = sum(window) / period
        var = sum((item - mean) ** 2 for item in window) / (period - 1)
        sigma = math.sqrt(var)
        middle[index] = mean
        upper[index] = mean + deviations * sigma
        lower[index] = mean - deviations * sigma
    return middle, upper, lower


def adx(highs: list[float], lows: list[float], closes: list[float], period: int) -> tuple[list[float], list[float], list[float]]:
    """Wilder-style ADX, +DI, and -DI. A zero true range does not divide."""
    size = len(closes)
    adx_values = _nan_list(size)
    plus = _nan_list(size)
    minus = _nan_list(size)
    if period < 1 or size == 0 or len(highs) != size or len(lows) != size:
        return adx_values, plus, minus
    alpha = 1 / period
    smooth_tr = 0.0
    smooth_plus = 0.0
    smooth_minus = 0.0
    dx_avg = 0.0
    started = False
    for index in range(size):
        if index == 0:
            tr = highs[0] - lows[0]
            plus_dm = 0.0
            minus_dm = 0.0
        else:
            up_move = highs[index] - highs[index - 1]
            down_move = lows[index - 1] - lows[index]
            plus_dm = up_move if up_move > down_move and up_move > 0 else 0.0
            minus_dm = down_move if down_move > up_move and down_move > 0 else 0.0
            previous = closes[index - 1]
            tr = max(highs[index] - lows[index], abs(highs[index] - previous), abs(lows[index] - previous))
        if index == 0:
            smooth_tr = tr
            smooth_plus = plus_dm
            smooth_minus = minus_dm
        else:
            smooth_tr = alpha * tr + (1 - alpha) * smooth_tr
            smooth_plus = alpha * plus_dm + (1 - alpha) * smooth_plus
            smooth_minus = alpha * minus_dm + (1 - alpha) * smooth_minus
        if smooth_tr <= 0 or index < period:
            continue
        plus_di = 100 * smooth_plus / smooth_tr
        minus_di = 100 * smooth_minus / smooth_tr
        plus[index] = plus_di
        minus[index] = minus_di
        total = plus_di + minus_di
        dx = 0.0 if total <= 0 else 100 * abs(plus_di - minus_di) / total
        if not started:
            dx_avg = dx
            started = True
        else:
            dx_avg = alpha * dx + (1 - alpha) * dx_avg
        adx_values[index] = dx_avg
    return adx_values, plus, minus
