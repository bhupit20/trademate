"""P&L after fees, slippage, and an estimated tax line.

Stock charges come from the engine's cost model. The tax figures are statutory
estimates for a retail book: intraday equity is speculative business income,
delivery is short-term capital gains, and crypto is virtual digital asset
income under section 115BBH plus 1% TDS. They are not a tax computation.
"""

from __future__ import annotations

from dataclasses import dataclass

DISCLAIMER = "Estimate, not tax advice."
SPECULATIVE_RATE = 0.30
STCG_RATE = 0.20
VDA_RATE = 0.30
TDS_RATE = 0.01


@dataclass(frozen=True)
class Leg:
    """One closed round trip. Prices are fills. ``fees`` is absolute quote currency."""

    product: str
    quantity: float
    entry: float
    exit: float
    fees: float
    slippage: float = 0.0

    @property
    def gross(self) -> float:
        return (self.exit - self.entry) * self.quantity


@dataclass(frozen=True)
class PnlReport:
    currency: str
    gross: float
    fees: float
    slippage: float
    tax_estimate: float
    tds_estimate: float
    net: float
    tax_label: str
    disclaimer: str
    fees_label: str
    trades: int
    unrealized_gross: float = 0.0

    def to_dict(self) -> dict:
        return {
            "currency": self.currency,
            "gross": _round(self.gross),
            "fees": _round(self.fees),
            "slippage": _round(self.slippage),
            "tax_estimate": _round(self.tax_estimate),
            "tds_estimate": _round(self.tds_estimate),
            "net": _round(self.net),
            "tax_label": self.tax_label,
            "disclaimer": self.disclaimer,
            "fees_label": self.fees_label,
            "trades": self.trades,
            "unrealized_gross": _round(self.unrealized_gross),
        }


def _round(value: float) -> float:
    return round(float(value), 2)


def _bucket_tax(legs: list[Leg], product: str, rate: float) -> float:
    net = sum(leg.gross - leg.fees - leg.slippage for leg in legs if leg.product.upper() == product)
    if net <= 0:
        return 0.0
    return net * rate


def stock_pnl(legs: list[Leg], *, currency: str = "INR", unrealized_gross: float = 0.0) -> PnlReport:
    """Charges are ``fees``. Slippage is already inside the fill, so it stays 0 here."""
    gross = sum(leg.gross for leg in legs)
    fees = sum(leg.fees for leg in legs)
    products = {leg.product.upper() for leg in legs}
    mis_tax = _bucket_tax(legs, "MIS", SPECULATIVE_RATE)
    cnc_tax = _bucket_tax(legs, "CNC", STCG_RATE)
    tax = mis_tax + cnc_tax
    if products <= {"MIS"} or (not products and True):
        label = (
            "Intraday speculative business income estimated at 30% of positive MIS net. "
            "Slab rates vary. Estimate, not tax advice."
        )
    elif products <= {"CNC"}:
        label = (
            "Listed-equity STCG estimated at 20% of positive CNC net. "
            "Cess is not included. Estimate, not tax advice."
        )
    else:
        label = (
            "Intraday speculative income estimated at 30% of positive MIS net, "
            "and STCG estimated at 20% of positive CNC net. Estimate, not tax advice."
        )
    if not legs:
        label = "No closed stock trades yet. " + DISCLAIMER
    return PnlReport(
        currency=currency,
        gross=gross,
        fees=fees,
        slippage=0.0,
        tax_estimate=tax,
        tds_estimate=0.0,
        net=gross - fees - tax,
        tax_label=label,
        disclaimer=DISCLAIMER,
        fees_label="Charges",
        trades=len(legs),
        unrealized_gross=unrealized_gross,
    )


def crypto_pnl(
    legs: list[Leg],
    *,
    currency: str = "USDT",
    unrealized_gross: float = 0.0,
) -> PnlReport:
    """30% of each winning trade's price gain. Losses do not reduce that tax.

    TDS is 1% of sale value. It is a withholding credit against the 30%, so
    net does not subtract it again.
    """
    gross = sum(leg.gross for leg in legs)
    fees = sum(leg.fees for leg in legs)
    slippage = sum(leg.slippage for leg in legs)
    tax = sum(max(0.0, leg.gross) * VDA_RATE for leg in legs)
    tds = sum(max(0.0, leg.exit * leg.quantity) * TDS_RATE for leg in legs)
    label = (
        "Indian VDA tax estimated at 30% of each winning trade's price gain. "
        "Losses are not netted. TDS estimated at 1% of sale value is a withholding "
        "credit against that tax, not a second charge. Estimate, not tax advice."
    )
    if not legs:
        label = "No closed crypto trades yet. " + DISCLAIMER
    return PnlReport(
        currency=currency,
        gross=gross,
        fees=fees,
        slippage=slippage,
        tax_estimate=tax,
        tds_estimate=tds,
        net=gross - fees - slippage - tax,
        tax_label=label,
        disclaimer=DISCLAIMER,
        fees_label="Fees",
        trades=len(legs),
        unrealized_gross=unrealized_gross,
    )


def legs_from_freqtrade(trades: list[dict], *, slippage_rate: float, fee_rate: float) -> list[Leg]:
    """Closed freqtrade trades. Open rows are skipped."""
    legs: list[Leg] = []
    for trade in trades:
        if trade.get("is_open"):
            continue
        try:
            quantity = float(trade.get("amount") or 0)
            entry = float(trade.get("open_rate") or 0)
            exit_price = float(trade.get("close_rate") or 0)
        except (TypeError, ValueError):
            continue
        if quantity <= 0 or entry <= 0 or exit_price <= 0:
            continue
        fees = _freqtrade_fees(trade, quantity, entry, exit_price, fee_rate)
        slippage = (entry + exit_price) * quantity * slippage_rate
        legs.append(Leg("spot", quantity, entry, exit_price, fees, slippage))
    return legs


def _freqtrade_fees(trade: dict, quantity: float, entry: float, exit_price: float, fee_rate: float) -> float:
    costs = 0.0
    used_absolute = False
    for key in ("fee_open_cost", "fee_close_cost"):
        raw = trade.get(key)
        if raw is None:
            continue
        try:
            costs += abs(float(raw))
            used_absolute = True
        except (TypeError, ValueError):
            continue
    if used_absolute and costs > 0:
        return costs
    try:
        open_rate = float(trade.get("fee_open") or 0)
        close_rate = float(trade.get("fee_close") or 0)
    except (TypeError, ValueError):
        open_rate = close_rate = 0.0
    if open_rate or close_rate:
        return entry * quantity * open_rate + exit_price * quantity * close_rate
    return (entry + exit_price) * quantity * fee_rate


def format_pnl_lines(report: dict) -> str:
    currency = report.get("currency") or ""
    lines = [
        f"gross {_money(report.get('gross'))} {currency}".rstrip(),
        f"{(report.get('fees_label') or 'fees').lower()} {_money(report.get('fees'))} {currency}".rstrip(),
    ]
    slippage = float(report.get("slippage") or 0)
    if slippage:
        lines.append(f"slippage {_money(slippage)} {currency}".rstrip())
    lines.append(f"tax {_money(report.get('tax_estimate'))} {currency}".rstrip())
    tds = float(report.get("tds_estimate") or 0)
    if tds:
        lines.append(f"tds {_money(tds)} {currency}".rstrip())
    lines.append(f"net {_money(report.get('net'))} {currency}".rstrip())
    note = report.get("disclaimer") or DISCLAIMER
    lines.append(str(note))
    return "\n".join(lines)


def _money(value: object) -> str:
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return "0.00"
