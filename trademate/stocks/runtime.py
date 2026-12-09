"""Build a paper or live stock engine from config. Paper never places account calls."""

from __future__ import annotations

import secrets
from datetime import datetime
from pathlib import Path

from trademate.risk_engine import RiskEngine

from .calendar import IST, MarketCalendar, load_holidays
from .config import StocksConfig
from .engine import StockEngine
from .instruments import InstrumentBook
from .ledger import PaperLedger
from .live import LiveAccount
from .market import EmptyMarket, UpstoxMarket
from .preflight import PreflightReport, run_stocks_preflight
from .tokens import resolve_token
from .upstox import UpstoxClient, probe_account


def ensure_api_login(config: StocksConfig, path: Path) -> None:
    """Fill an empty API password from a gitignored file, creating one if needed."""
    data: dict[str, str] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                key, value = line.split("=", 1)
                data[key.strip()] = value.strip()
    if not config.api.username:
        config.api.username = data.get("username") or "trademate"
    if not config.api.password:
        config.api.password = data.get("password") or secrets.token_urlsafe(18)
    if not config.api.jwt_secret_key:
        config.api.jwt_secret_key = data.get("jwt_secret") or secrets.token_urlsafe(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                f"username={config.api.username}",
                f"password={config.api.password}",
                f"jwt_secret={config.api.jwt_secret_key}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    path.chmod(0o600)


def build_engine(
    config: StocksConfig,
    *,
    environ: dict[str, str] | None = None,
    now: datetime | None = None,
    client: UpstoxClient | None = None,
    probe: bool = True,
    live_report: PreflightReport | None = None,
) -> StockEngine:
    moment = now or datetime.now(IST)
    book = InstrumentBook.load(config.instruments_file)
    token = None if client is not None else resolve_token(
        environ,
        oauth_file=Path(config.token_file),
        now=moment,
    )
    if client is None and token is not None:
        client = UpstoxClient(token.access_token)
    account_message = ""
    if config.dry_run:
        account = PaperLedger.load(
            Path(config.state_dir) / "paper_ledger.json",
            config.costs,
            config.slippage_rate,
            config.starting_capital,
        )
        if client is not None and probe:
            account_message = probe_account(client)
        market = UpstoxMarket(client, book) if client is not None else EmptyMarket()
    else:
        if live_report is None or not live_report.ok:
            raise RuntimeError("Live mode was not authorized.")
        if client is None:
            raise RuntimeError("Live mode has no Upstox client.")
        account = LiveAccount(client, book, config.slippage_rate)
        market = UpstoxMarket(client, book)
    equity = account.equity({})
    if equity <= 0:
        equity = config.starting_capital
    risk_path = Path(config.state_dir) / "risk_state.json"
    risk = RiskEngine.load_or_create(config.risk, risk_path, equity, moment)
    calendar = MarketCalendar(
        load_holidays(config.holidays_file),
        preopen=config.preopen,
        open_at=config.open_at,
        close_at=config.close_at,
        mis_square_off=config.mis_square_off,
    )
    return StockEngine(
        config,
        account,
        market,
        calendar,
        risk,
        account_message=account_message,
        token_source=token.label if token else "",
        token_extended=token.is_extended if token else None,
        risk_path=risk_path,
    )


def check_live(config: StocksConfig, environ: dict[str, str], now: datetime | None = None) -> PreflightReport:
    moment = now or datetime.now(IST)
    token = resolve_token(environ, oauth_file=Path(config.token_file), now=moment)
    client = UpstoxClient(token.access_token) if token else None

    def account_check() -> None:
        if client is None:
            raise RuntimeError("no client")
        client.get_profile()

    return run_stocks_preflight(
        config,
        environ=environ,
        now=moment,
        token=token,
        account_check=account_check if client else None,
    )
