"""Pandas indicators for the crypto candidates.

ADX matches the Wilder-style function on TradeMateTrendV2. New strategies
import it from here so that file stays the V2 implementation of record.
"""

from __future__ import annotations

import pandas as pd
from pandas import DataFrame


def true_range(dataframe: DataFrame) -> pd.Series:
    previous = dataframe["close"].shift(1)
    return pd.concat(
        [
            dataframe["high"] - dataframe["low"],
            (dataframe["high"] - previous).abs(),
            (dataframe["low"] - previous).abs(),
        ],
        axis=1,
    ).max(axis=1)


def atr(dataframe: DataFrame, period: int) -> pd.Series:
    return true_range(dataframe).ewm(alpha=1 / period, adjust=False).mean()


def adx(dataframe: DataFrame, period: int) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Wilder-style ADX. A zero true range does not divide."""
    high = dataframe["high"]
    low = dataframe["low"]
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)
    alpha = 1 / period
    smoothed_range = true_range(dataframe).ewm(alpha=alpha, adjust=False).mean()
    span = smoothed_range.where(smoothed_range > 0)
    plus_di = 100 * plus_dm.ewm(alpha=alpha, adjust=False).mean() / span
    minus_di = 100 * minus_dm.ewm(alpha=alpha, adjust=False).mean() / span
    directional_sum = plus_di + minus_di
    directional = directional_sum.where(directional_sum > 0)
    dx = 100 * (plus_di - minus_di).abs() / directional
    return dx.ewm(alpha=alpha, adjust=False).mean(), plus_di, minus_di


def rsi(close: pd.Series, period: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    alpha = 1 / period
    avg_gain = gain.ewm(alpha=alpha, adjust=False).mean()
    avg_loss = loss.ewm(alpha=alpha, adjust=False).mean()
    rs = avg_gain / avg_loss.where(avg_loss > 0)
    return 100 - (100 / (1 + rs))


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[pd.Series, pd.Series]:
    line = close.ewm(span=fast, adjust=False).mean() - close.ewm(span=slow, adjust=False).mean()
    signal_line = line.ewm(span=signal, adjust=False).mean()
    return line, signal_line
