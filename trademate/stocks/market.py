"""Upstox prices for the engine. Paper mode only uses market-data routes."""

from __future__ import annotations

from datetime import datetime, timedelta

from .calendar import IST
from .instruments import InstrumentBook
from .strategy import Candle
from .upstox import UpstoxClient, UpstoxError

TIMEFRAMES = {
    "1m": ("minutes", "1"),
    "15m": ("minutes", "15"),
    "1h": ("hours", "1"),
    "4h": ("hours", "4"),
    "1d": ("days", "1"),
}


def parse_candles(rows: list) -> list[Candle]:
    candles: list[Candle] = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        stamp = str(row[0]).replace("Z", "+00:00")
        moment = datetime.fromisoformat(stamp)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=IST)
        volume = float(row[5]) if len(row) > 5 and row[5] is not None else 0.0
        candles.append(
            Candle(
                time=moment,
                open=float(row[1]),
                high=float(row[2]),
                low=float(row[3]),
                close=float(row[4]),
                volume=volume,
            )
        )
    candles.sort(key=lambda candle: candle.time)
    return candles


class EmptyMarket:
    """Used when no Upstox token is configured. Prices stay blank."""

    def ltp_symbols(self, symbols: list[str]) -> dict[str, float]:
        del symbols
        return {}

    def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        del symbol, timeframe, limit
        return []


class UpstoxMarket:
    """LTP and candles only. No profile, funds, positions, or orders."""

    def __init__(self, client: UpstoxClient, book: InstrumentBook) -> None:
        self.client = client
        self.book = book

    def ltp_symbols(self, symbols: list[str]) -> dict[str, float]:
        pairs = [(symbol, self.book.key(symbol)) for symbol in symbols]
        by_key = self.client.ltp([key for _, key in pairs])
        out: dict[str, float] = {}
        for symbol, key in pairs:
            if key in by_key:
                out[symbol] = by_key[key]
        return out

    def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        unit, interval = TIMEFRAMES.get(timeframe, ("minutes", "15"))
        key = self.book.key(symbol)
        today = datetime.now(IST).date()
        span = _lookback_days(timeframe, limit)
        rows = self.client.historical_candles(
            key,
            unit,
            interval,
            today.isoformat(),
            (today - timedelta(days=span)).isoformat(),
        )
        return parse_candles(rows)[-limit:]


def _lookback_days(timeframe: str, limit: int) -> int:
    if timeframe == "1d":
        return limit + 15
    if timeframe == "4h":
        return max(40, limit)
    if timeframe == "1h":
        return max(20, limit // 5)
    return max(10, limit // 20)


__all__ = ["EmptyMarket", "UpstoxMarket", "UpstoxError", "parse_candles", "TIMEFRAMES"]
