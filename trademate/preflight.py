"""Refuse to start live trading unless the safety checks pass.

Dry-run is unchanged: a configuration with ``dry_run`` true (or omitted) skips
these checks. Live mode (``dry_run`` false) must have credentials, a trade-only
key when that can be verified, the Risk Engine in force, an explicit capital
cap, and ``TRADEMATE_LIVE_CONFIRM=yes``.
"""

from __future__ import annotations

import importlib.util
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

from .risk_engine import RiskConfig
from .withdrawal import WithdrawalCheck, check_withdrawal_permission

# Live trading may tighten these. It may not loosen them.
_LIVE_CEILINGS: dict[str, tuple[str, float]] = {
    "max_deployed_pct": ("at most", 0.50),
    "max_daily_loss_pct": ("at most", 0.02),
    "max_weekly_loss_pct": ("at most", 0.04),
    "risk_per_trade_pct": ("at most", 0.005),
    "max_asset_exposure_pct": ("at most", 0.20),
    "max_open_positions": ("at most", 3),
    "min_reward_risk": ("at least", 3.0),
}

_PLACEHOLDERS = {
    "your_key",
    "your_secret",
    "your_api_key",
    "your_api_secret",
    "changeme",
    "change-me",
    "replace_me",
    "replace-me",
    "secret",
    "password",
    "todo",
    "xxx",
    "none",
    "null",
}

_PASSWORD_EXCHANGES = {"okx", "kucoin", "kucoinfutures", "coinbase", "coinbaseinternational"}

StrategyChecker = Callable[[dict], tuple[bool, str]]
WithdrawalChecker = Callable[[str, str, str], WithdrawalCheck]


@dataclass(frozen=True)
class PreflightReport:
    ok: bool
    errors: tuple[str, ...]
    warnings: tuple[str, ...]


def _positive_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _credential_problem(value: object, label: str) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return f"Exchange {label} is missing. Put it in the environment or config/config.secrets.json."
    text = value.strip()
    if text.lower() in _PLACEHOLDERS or len(text) < 8:
        return f"Exchange {label} still looks like a placeholder."
    return None


def load_strategy_class(name: str, user_data_dir: Path):
    """Find ``name`` in ``user_data_dir/strategies`` without installing a plugin."""
    strategies = Path(user_data_dir) / "strategies"
    if not strategies.is_dir():
        return None
    for path in sorted(strategies.glob("*.py")):
        if path.name.startswith("_"):
            continue
        module_name = f"trademate_user_strategy_{path.stem}"
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            continue
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cls = getattr(module, name, None)
        if isinstance(cls, type):
            return cls
    return None


def default_strategy_checker(config: dict) -> tuple[bool, str]:
    name = config.get("strategy") or ""
    if not isinstance(name, str) or not name.strip():
        return False, "Set the strategy to a TradeMate strategy (for example TradeMateTrend)."
    userdir = Path(config.get("user_data_dir") or "user_data")
    try:
        cls = load_strategy_class(name.strip(), userdir)
    except Exception as exc:
        return False, f"Could not load strategy {name} ({type(exc).__name__})."
    if cls is None:
        return False, f"Strategy {name} was not found under {userdir / 'strategies'}."
    from .strategy_base import TradeMateBase

    if not issubclass(cls, TradeMateBase):
        return False, f"Strategy {name} does not use the TradeMate Risk Engine."
    return True, "ok"


def run_preflight(
    config: Mapping,
    *,
    environ: Mapping[str, str],
    withdrawal_checker: WithdrawalChecker | None = None,
    strategy_checker: StrategyChecker | None = None,
) -> PreflightReport:
    """Return a report. ``ok`` is false only when live trading must be refused."""
    if config.get("dry_run", True) is not False:
        return PreflightReport(
            True,
            (),
            ("Dry-run mode; live checks were not applied.",),
        )

    errors: list[str] = []
    warnings: list[str] = []
    checker = withdrawal_checker or (
        lambda exchange, key, secret: check_withdrawal_permission(exchange, key, secret)
    )
    uses_risk_engine = strategy_checker or default_strategy_checker

    if environ.get("TRADEMATE_LIVE_CONFIRM") != "yes":
        errors.append("Set TRADEMATE_LIVE_CONFIRM=yes to start live trading.")

    exchange = config.get("exchange") if isinstance(config.get("exchange"), dict) else {}
    name = str(exchange.get("name") or "").strip()
    if not name:
        errors.append("Set exchange.name. Binance is the usual choice; other exchange ids are allowed.")
    key_problem = _credential_problem(exchange.get("key"), "API key")
    secret_problem = _credential_problem(exchange.get("secret"), "API secret")
    if key_problem:
        errors.append(key_problem)
    if secret_problem:
        errors.append(secret_problem)
    if name.lower() in _PASSWORD_EXCHANGES:
        password_problem = _credential_problem(exchange.get("password"), "API password")
        if password_problem:
            errors.append(password_problem + " This exchange requires one.")

    if name and not key_problem and not secret_problem:
        try:
            result = checker(name, str(exchange.get("key")).strip(), str(exchange.get("secret")).strip())
        except Exception:
            result = WithdrawalCheck("unknown", "The withdrawal check crashed.")
        if result.status == "enabled":
            errors.append(
                "The API key is allowed to withdraw. Create a trade-only key with withdrawals disabled."
            )
        elif result.status == "rejected":
            errors.append(result.detail or "The exchange rejected the API key.")
        elif result.status == "unknown":
            warnings.append(
                result.detail
                or "Could not verify that the API key has withdrawals disabled. Confirm that on the exchange."
            )
        elif result.status != "disabled":
            warnings.append("Withdrawal check returned an unexpected result. Confirm the key cannot withdraw.")

    raw_risk = config.get("trademate_risk")
    risk_cfg: RiskConfig | None = None
    if not isinstance(raw_risk, dict) or not raw_risk:
        errors.append("trademate_risk is missing, so the Risk Engine is not configured.")
    else:
        if "max_deployed_pct" not in raw_risk:
            errors.append("Set trademate_risk.max_deployed_pct. Live trading will not assume the 50% cap.")
        try:
            risk_cfg = RiskConfig(**raw_risk)
        except (TypeError, ValueError) as exc:
            errors.append(f"trademate_risk is invalid: {exc}")
            risk_cfg = None
        if risk_cfg is not None:
            for field, (phrase, limit) in _LIVE_CEILINGS.items():
                current = getattr(risk_cfg, field)
                looser = current > limit if phrase == "at most" else current < limit
                if looser:
                    errors.append(
                        f"trademate_risk.{field} is {current}, looser than the live ceiling ({phrase} {limit})."
                    )

    cap = _positive_number(raw_risk.get("max_capital_quote")) if isinstance(raw_risk, dict) else None
    if cap is None:
        errors.append("Set trademate_risk.max_capital_quote to the most quote currency this bot may size against.")
    available = _positive_number(config.get("available_capital"))
    if available is None:
        errors.append("Set available_capital to the quote amount the bot is allowed to use.")
    elif cap is not None and available > cap:
        errors.append("available_capital is higher than trademate_risk.max_capital_quote.")

    try:
        ok, detail = uses_risk_engine(dict(config))
    except Exception as exc:
        ok, detail = False, f"Could not confirm the Risk Engine is active ({type(exc).__name__})."
    if not ok:
        errors.append(detail)

    api = config.get("api_server") if isinstance(config.get("api_server"), dict) else None
    if api and api.get("enabled"):
        password = api.get("password")
        if not isinstance(password, str) or not password.strip() or password.strip().lower() in _PLACEHOLDERS:
            warnings.append("api_server is enabled without a real password. Set one in config/config.local.json.")

    return PreflightReport(not errors, tuple(errors), tuple(warnings))
