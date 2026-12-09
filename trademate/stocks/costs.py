"""Approximate NSE equity costs. Figures are configurable and not a contract note.

Defaults follow the statutory schedule in force for equity cash (STT 0.1%
delivery on both sides, STT 0.025% intraday on the sell, stamp duty on the
buy, NSE transaction charge, SEBI turnover fee, 18% GST on brokerage plus
exchange and SEBI charges) and a discount-broker brokerage cap. Check them
against your own contract note before relying on the fill price.
"""

from __future__ import annotations

from dataclasses import dataclass


def _paise(value: float) -> float:
    return round(value + 1e-9, 2)


@dataclass(frozen=True)
class CostBreakdown:
    brokerage: float
    stt: float
    exchange: float
    sebi: float
    stamp: float
    gst: float
    dp: float

    @property
    def total(self) -> float:
        return _paise(self.brokerage + self.stt + self.exchange + self.sebi + self.stamp + self.gst + self.dp)


@dataclass(frozen=True)
class CostConfig:
    intraday_brokerage_pct: float = 0.0005  # 0.05% of turnover
    intraday_brokerage_cap: float = 20.0
    delivery_brokerage_flat: float = 20.0
    stt_delivery_buy: float = 0.001
    stt_delivery_sell: float = 0.001
    stt_intraday_sell: float = 0.00025
    exchange_pct: float = 0.0000307
    sebi_pct: float = 0.000001  # ₹10 per crore
    stamp_delivery_buy: float = 0.00015
    stamp_intraday_buy: float = 0.00003
    gst_pct: float = 0.18
    dp_delivery_sell: float = 20.0

    def breakdown(self, *, side: str, product: str, turnover: float) -> CostBreakdown:
        side = side.upper()
        product = product.upper()
        if side not in {"BUY", "SELL"}:
            raise ValueError("side must be BUY or SELL")
        if product not in {"MIS", "CNC"}:
            raise ValueError("product must be MIS or CNC")
        if turnover < 0:
            raise ValueError("turnover cannot be negative")
        if product == "MIS":
            brokerage = min(self.intraday_brokerage_cap, turnover * self.intraday_brokerage_pct)
        else:
            brokerage = self.delivery_brokerage_flat
        stt = 0.0
        if product == "CNC" and side == "BUY":
            stt = turnover * self.stt_delivery_buy
        elif product == "CNC" and side == "SELL":
            stt = turnover * self.stt_delivery_sell
        elif product == "MIS" and side == "SELL":
            stt = turnover * self.stt_intraday_sell
        exchange = turnover * self.exchange_pct
        sebi = turnover * self.sebi_pct
        stamp = 0.0
        if side == "BUY":
            rate = self.stamp_delivery_buy if product == "CNC" else self.stamp_intraday_buy
            stamp = turnover * rate
        brokerage, stt, exchange, sebi, stamp = (
            _paise(brokerage),
            _paise(stt),
            _paise(exchange),
            _paise(sebi),
            _paise(stamp),
        )
        gst = _paise(self.gst_pct * (brokerage + exchange + sebi))
        dp = _paise(self.dp_delivery_sell) if product == "CNC" and side == "SELL" else 0.0
        return CostBreakdown(brokerage, stt, exchange, sebi, stamp, gst, dp)
