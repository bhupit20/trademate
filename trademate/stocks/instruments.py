"""Symbol to Upstox instrument_key lookup.

A small NSE large-cap map ships with the repo so paper mode and tests can
resolve the starter watchlist without a download. ``parse_master`` reads the
official beginning-of-day JSON (one object per instrument) and keeps NSE
equities. The download URL is the public instrument file, not an account API.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

# Stable ISINs for the starter watchlist. The BOD file overrides these.
SEED: dict[str, str] = {
    "RELIANCE": "NSE_EQ|INE002A01018",
    "TCS": "NSE_EQ|INE467B01029",
    "HDFCBANK": "NSE_EQ|INE040A01034",
    "INFY": "NSE_EQ|INE009A01021",
    "ICICIBANK": "NSE_EQ|INE090A01021",
}

NSE_MASTER_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"


def parse_master(payload: bytes | str) -> dict[str, str]:
    """Map trading symbol to instrument_key from a BOD JSON or gzip body."""
    raw = payload.encode() if isinstance(payload, str) else payload
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    rows = json.loads(raw)
    if isinstance(rows, dict):
        rows = rows.get("data", rows.get("instruments", []))
    found: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("trading_symbol") or row.get("tradingsymbol") or "").upper()
        key = str(row.get("instrument_key") or "")
        if not symbol or not key:
            continue
        exchange = str(row.get("exchange") or "NSE").upper()
        kind = str(row.get("instrument_type") or row.get("instrumentType") or "EQ").upper()
        segment = str(row.get("segment") or "").upper()
        if exchange not in {"NSE", ""}:
            continue
        if kind not in {"EQ", ""}:
            continue
        if segment and segment not in {"NSE_EQ", "EQ"}:
            continue
        found[symbol] = key
    return found


class InstrumentBook:
    def __init__(self, extra: dict[str, str] | None = None) -> None:
        self.map = dict(SEED)
        if extra:
            self.map.update({k.upper(): v for k, v in extra.items()})

    @classmethod
    def load(cls, path: str | Path | None) -> "InstrumentBook":
        if path is None or not Path(path).is_file():
            return cls()
        file = Path(path)
        text = file.read_text(encoding="utf-8")
        payload = json.loads(text)
        if isinstance(payload, dict) and "trading_symbol" not in payload and "instrument_key" not in payload:
            # Either a symbol map or {"instruments": [...]} .
            if payload and all(isinstance(v, str) for v in payload.values()):
                return cls({str(k): str(v) for k, v in payload.items()})
        rows = payload if isinstance(payload, list) else payload.get("instruments", [])
        return cls(parse_master(json.dumps(rows).encode()))

    def key(self, symbol: str) -> str:
        name = symbol.upper().split("/")[0]
        if name not in self.map:
            raise KeyError(f"No instrument_key for {name}. Download the NSE instrument master.")
        return self.map[name]

    def symbol_for(self, instrument_key: str) -> str | None:
        for symbol, key in self.map.items():
            if key == instrument_key:
                return symbol
        return None
