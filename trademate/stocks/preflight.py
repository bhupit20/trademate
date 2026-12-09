"""Refuse live stock orders unless the same kind of checks the crypto bot uses pass.

Paper mode (``dry_run`` true) does not call Upstox account endpoints. Live
mode needs ``TRADEMATE_STOCKS_LIVE_CONFIRM=yes``, the Risk Engine at or inside
the published ceilings, ``max_capital_quote``, a token that has not lapsed
locally, and a successful account call from this machine. ``UDAPI1221`` is a
hard failure: the static IP on the Upstox app is not this machine.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Mapping

from trademate.risk_engine import RiskConfig

from . import EXTENDED_LIVE_HINT
from .config import StocksConfig
from .tokens import AccessToken, token_is_current
from .upstox import UpstoxError, account_failure_text

_LIVE_CEILINGS: dict[str, tuple[str, float]] = {
    "max_deployed_pct": ("at most", 0.50),
    "max_daily_loss_pct": ("at most", 0.02),
    "max_weekly_loss_pct": ("at most", 0.04),
    "risk_per_trade_pct": ("at most", 0.005),
    "max_asset_exposure_pct": ("at most", 0.20),
    "max_open_positions": ("at most", 3),
    "min_reward_risk": ("at least", 3.0),
}


@dataclass(frozen=True)
class PreflightReport:
    ok: bool
    errors: tuple[str, ...]
    warnings: tuple[str, ...]


AccountCheck = Callable[[], None]


def run_stocks_preflight(
    config: StocksConfig,
    *,
    environ: Mapping[str, str],
    now: datetime,
    token: AccessToken | None,
    account_check: AccountCheck | None = None,
) -> PreflightReport:
    if config.dry_run:
        return PreflightReport(True, (), ("Paper mode; live checks were not applied.",))

    errors: list[str] = []
    warnings: list[str] = []
    if environ.get("TRADEMATE_STOCKS_LIVE_CONFIRM") != "yes":
        errors.append("Set TRADEMATE_STOCKS_LIVE_CONFIRM=yes to start live stock trading.")
    if token is None or not token.access_token:
        errors.append("No Upstox access token. Run trademate-cli stocks login, or set UPSTOX_ACCESS_TOKEN.")
    elif not token_is_current(token, now):
        errors.append("The Upstox access token has expired. Run trademate-cli stocks login.")
    else:
        if account_check is None:
            errors.append("Live mode could not check the Upstox account from this machine.")
        else:
            try:
                account_check()
            except UpstoxError as exc:
                errors.extend(account_failure_text(exc, extended=token.is_extended))
            except Exception as exc:
                errors.append(f"Upstox account check failed ({type(exc).__name__}).")
            else:
                if token.is_extended:
                    warnings.append(EXTENDED_LIVE_HINT)

    risk: RiskConfig = config.risk
    for field, (phrase, limit) in _LIVE_CEILINGS.items():
        current = getattr(risk, field)
        looser = current > limit if phrase == "at most" else current < limit
        if looser:
            errors.append(f"trademate_risk.{field} is {current}, looser than the live ceiling ({phrase} {limit}).")
    if risk.max_capital_quote is None:
        errors.append("Set trademate_risk.max_capital_quote to the most INR this bot may size against.")
    if not config.api.password:
        warnings.append("The stock API has no password. Set one before exposing it beyond this machine.")
    return PreflightReport(not errors, tuple(errors), tuple(warnings))
