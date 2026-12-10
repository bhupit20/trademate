"""Stock engine tests. No network."""

from __future__ import annotations

import base64
import json
import threading
import urllib.request
from datetime import datetime, timedelta

import pytest

from trademate.risk_engine import RiskEngine
from trademate.stocks import EXTENDED_LIVE_HINT, STATIC_IP_MESSAGE
from trademate.stocks.auth import capture_code
from trademate.stocks.backtest import run_backtest
from trademate.stocks.calendar import IST, MarketCalendar, load_holidays
from trademate.stocks.config import load_config
from trademate.stocks.costs import CostConfig
from trademate.stocks.engine import StockEngine
from trademate.stocks.instruments import SEED, InstrumentBook, parse_master
from trademate.stocks.ledger import MarketClosed, OrderRequest, PaperLedger
from trademate.stocks.market import UpstoxMarket
from trademate.stocks.preflight import run_stocks_preflight
from trademate.stocks.runtime import build_engine
from trademate.stocks.server import serve
from trademate.stocks.service import StockService
from trademate.stocks.strategy import Candle, Proposal, TrendStrategy, crossed_above
from trademate.stocks.tokens import daily_expiry, resolve_token, save_oauth_token, token_is_current
from trademate.stocks.logsetup import configure_stock_logging
from trademate.stocks.upstox import CLOUDFLARE_MESSAGE, HFT, USER_AGENT, UpstoxClient, UpstoxError, authorization_url, probe_account

MORNING = datetime(2026, 12, 9, 10, 0, tzinfo=IST)


class FixedStrategy:
    def __init__(self, stop_pct: float = 0.02, multiple: float = 4.0) -> None:
        self.stop_pct = stop_pct
        self.multiple = multiple

    def proposal(self, symbol: str, candles: list[Candle], price: float, now: datetime | None = None) -> Proposal:
        del symbol, candles, now
        stop = price * (1 - self.stop_pct)
        return Proposal(stop, price + self.multiple * (price - stop))


class StaticMarket:
    def __init__(self, price: float = 2500.0) -> None:
        self.price = price

    def ltp_symbols(self, symbols: list[str]) -> dict[str, float]:
        return {symbol: self.price for symbol in symbols}

    def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        del symbol, timeframe, limit
        return []


def make_engine(tmp_path, strategy=None, product: str = "MIS", market=None):
    config = load_config("config/config.stocks.paper.json")
    config.state_dir = str(tmp_path)
    config.product = product
    config.watchlist = ("RELIANCE",)
    config.api.password = "secretsecret"
    config.api.jwt_secret_key = "jwt-secret-value"
    ledger = PaperLedger(config.starting_capital, config.costs, config.slippage_rate, tmp_path / "ledger.json")
    risk = RiskEngine(config.risk, config.starting_capital, MORNING)
    calendar = MarketCalendar(
        load_holidays("config/nse_holidays.json"),
        preopen=config.preopen,
        open_at=config.open_at,
        close_at=config.close_at,
        mis_square_off=config.mis_square_off,
    )
    engine = StockEngine(
        config,
        ledger,
        market or StaticMarket(),
        calendar,
        risk,
        strategy or FixedStrategy(),
        risk_path=tmp_path / "risk.json",
    )
    return engine


def test_session_boundaries_and_holidays():
    calendar = MarketCalendar(load_holidays("config/nse_holidays.json"))
    assert calendar.status(datetime(2026, 12, 9, 8, 59, tzinfo=IST)).phase == "closed"
    assert calendar.status(datetime(2026, 12, 9, 9, 0, tzinfo=IST)).phase == "preopen"
    assert calendar.status(datetime(2026, 12, 9, 9, 14, tzinfo=IST)).phase == "preopen"
    regular = calendar.status(datetime(2026, 12, 9, 9, 15, tzinfo=IST))
    assert regular.phase == "regular"
    assert regular.square_off_mis is False
    assert calendar.status(datetime(2026, 12, 9, 15, 14, tzinfo=IST)).square_off_mis is False
    square = calendar.status(datetime(2026, 12, 9, 15, 15, tzinfo=IST))
    assert square.phase == "regular"
    assert square.square_off_mis is True
    assert calendar.status(datetime(2026, 12, 9, 15, 30, tzinfo=IST)).phase == "closed"
    assert calendar.status(datetime(2026, 12, 12, 10, 0, tzinfo=IST)).reason == "weekend"
    holiday = calendar.status(datetime(2026, 1, 26, 10, 0, tzinfo=IST))
    assert holiday.phase == "holiday"
    assert "2026-12-25" in load_holidays("config/nse_holidays.json")


def test_cost_model_rounds_delivery_and_intraday():
    costs = CostConfig()
    delivery = costs.breakdown(side="BUY", product="CNC", turnover=10_000)
    assert delivery.brokerage == 20
    assert delivery.stt == 10
    assert delivery.stamp == 1.5
    assert delivery.exchange == 0.31
    assert delivery.sebi == 0.01
    assert delivery.gst == 3.66
    assert delivery.dp == 0
    assert delivery.total == round(20 + 10 + 1.5 + 0.31 + 0.01 + 3.66, 2)

    intraday = costs.breakdown(side="SELL", product="MIS", turnover=10_000)
    assert intraday.brokerage == 5
    assert intraday.stt == 2.5
    assert intraday.stamp == 0
    assert intraday.dp == 0
    assert intraday.gst == 0.96

    sold = costs.breakdown(side="SELL", product="CNC", turnover=10_000)
    assert sold.stt == 10
    assert sold.dp == 20
    assert sold.stamp == 0


def test_token_sources_and_daily_expiry(tmp_path):
    home = tmp_path / "home"
    (home / ".trademate").mkdir(parents=True)
    (home / ".trademate" / "upstox_access_token").write_text("extended-token\n", encoding="utf-8")
    oauth = tmp_path / "oauth.json"
    morning = datetime(2026, 12, 9, 10, 0, tzinfo=IST)
    found = resolve_token({}, home=home, oauth_file=oauth, now=morning)
    assert found is not None
    assert found.access_token == "extended-token"
    assert found.source == "home"
    assert token_is_current(found, datetime(2027, 6, 1, 4, 0, tzinfo=IST))

    env = resolve_token({"UPSTOX_ACCESS_TOKEN": "from-env"}, home=home, oauth_file=oauth, now=morning)
    assert env is not None and env.source == "env" and env.access_token == "from-env"

    issued = datetime(2026, 12, 9, 20, 0, tzinfo=IST)
    saved = save_oauth_token(oauth, "daily-token", issued_at=issued, is_extended=False)
    assert saved.expires_at is not None
    assert saved.expires_at.astimezone(IST) == datetime(2026, 12, 10, 3, 30, tzinfo=IST)
    assert token_is_current(saved, datetime(2026, 12, 10, 3, 0, tzinfo=IST))
    assert not token_is_current(saved, datetime(2026, 12, 10, 3, 30, tzinfo=IST))
    assert daily_expiry(datetime(2026, 12, 9, 2, 30, tzinfo=IST)) == datetime(2026, 12, 9, 3, 30, tzinfo=IST)
    assert oauth.stat().st_mode & 0o777 == 0o600

    current = resolve_token({}, home=home, oauth_file=oauth, now=issued)
    assert current is not None and current.source == "file" and current.access_token == "daily-token"
    later = resolve_token({}, home=home, oauth_file=oauth, now=datetime(2026, 12, 10, 4, 0, tzinfo=IST))
    assert later is not None and later.source == "home"

    extended = save_oauth_token(
        tmp_path / "extended.json",
        "long-token",
        issued_at=issued,
        is_extended=True,
        expires_at=datetime(2027, 12, 1, tzinfo=IST),
    )
    assert token_is_current(extended, datetime(2026, 12, 10, 4, 0, tzinfo=IST))
    assert extended.is_extended is True


def test_ltp_v2_and_static_ip_error_and_order_url():
    calls: list[tuple[str, str, bytes | None]] = []

    def transport(method, url, headers, body, timeout):
        del headers, timeout
        calls.append((method, url, body))
        if url.startswith("https://api.upstox.com/v2/market-quote/ltp"):
            payload = {
                "status": "success",
                "data": {
                    "NSE_EQ:INE002A01018": {
                        "last_price": 200,
                        "instrument_token": "NSE_EQ|INE002A01018",
                    }
                },
            }
            return 200, json.dumps(payload).encode()
        if "/user/profile" in url:
            body = {
                "status": "error",
                "errors": [
                    {
                        "errorCode": "UDAPI1221",
                        "message": "permitted only when requested from the static IP configured in your account",
                    }
                ],
            }
            return 401, json.dumps(body).encode()
        if url.startswith(f"{HFT}/v3/order/place"):
            return 200, b'{"status":"success","data":{"order_id":"1"}}'
        raise AssertionError(url)

    client = UpstoxClient("token-value", transport=transport)
    assert client.ltp(["NSE_EQ|INE002A01018"])["NSE_EQ|INE002A01018"] == 200
    assert "/v2/market-quote/ltp?" in calls[0][1]
    assert "NSE_EQ%7CINE002A01018" in calls[0][1]
    with pytest.raises(UpstoxError) as raised:
        client.get_profile()
    assert raised.value.static_ip_blocked
    assert str(raised.value) == STATIC_IP_MESSAGE
    assert probe_account(client) == STATIC_IP_MESSAGE
    order_id = client.place_order(
        instrument_token="NSE_EQ|INE002A01018",
        quantity=1,
        product="MIS",
        transaction_type="BUY",
    )
    assert order_id == "1"
    placed = json.loads(calls[-1][2] or b"{}")
    assert placed["product"] == "I"
    assert placed["market_protection"] == -1
    assert calls[-1][0] == "POST"
    assert calls[-1][1] == f"{HFT}/v3/order/place"


def test_authorization_url_and_localhost_callback():
    url = authorization_url("app-key", "http://127.0.0.1:8765/callback", "state123")
    assert url.startswith("https://api.upstox.com/v2/login/authorization/dialog?")
    assert "response_type=code" in url
    assert "client_id=app-key" in url
    box: dict[str, object] = {}

    def run() -> None:
        try:
            box["code"] = capture_code("http://127.0.0.1:8765/callback", "state123", timeout=5)
        except Exception as exc:
            box["error"] = exc

    thread = threading.Thread(target=run)
    thread.start()
    deadline = datetime.now().timestamp() + 3
    while datetime.now().timestamp() < deadline:
        try:
            urllib.request.urlopen("http://127.0.0.1:8765/callback?code=auth-code&state=state123", timeout=0.3)
            break
        except Exception:
            pass
    thread.join(5)
    assert box.get("code") == "auth-code"


def test_paper_fill_charges_and_does_not_call_account_routes(tmp_path):
    calls: list[str] = []

    def transport(method, url, headers, body, timeout):
        del method, headers, body, timeout
        calls.append(url)
        if "/v2/market-quote/ltp" in url:
            payload = {
                "status": "success",
                "data": {"NSE_EQ|INE002A01018": {"last_price": 2500, "instrument_token": "NSE_EQ|INE002A01018"}},
            }
            return 200, json.dumps(payload).encode()
        if "/v3/historical-candle/" in url:
            return 200, b'{"status":"success","data":{"candles":[]}}'
        raise AssertionError(url)

    market = UpstoxMarket(UpstoxClient("extended", transport=transport), InstrumentBook())
    engine = make_engine(tmp_path, market=market)
    engine.start()
    engine.step(MORNING)
    positions = engine.account.positions_list()
    assert len(positions) == 1
    position = positions[0]
    assert position.product == "MIS"
    assert position.symbol == "RELIANCE"
    assert position.costs_in > 0
    assert engine.account.cash < engine.account.starting_capital - position.entry * position.quantity
    assert calls
    assert all("/v2/market-quote/" in url or "/v3/historical-candle/" in url for url in calls)
    assert not any(piece in url for url in calls for piece in ("/user/", "/order", "/portfolio/", "funds"))
    assert SEED["RELIANCE"] == "NSE_EQ|INE002A01018"


def test_static_ip_probe_does_not_block_a_paper_entry(tmp_path):
    class Profile:
        def get_profile(self):
            raise UpstoxError(401, "blocked", code="UDAPI1221")

    message = probe_account(Profile())  # type: ignore[arg-type]
    engine = make_engine(tmp_path)
    engine.account_message = message
    engine.start()
    engine.step(MORNING)
    assert engine.account.positions_list()
    assert engine.account_message == STATIC_IP_MESSAGE


def test_risk_rejects_a_poor_reward_and_a_halt_flattens(tmp_path):
    engine = make_engine(tmp_path, strategy=FixedStrategy(multiple=1))
    engine.start()
    engine.step(MORNING)
    assert engine.account.positions_list() == []
    assert "reward/risk" in engine.last_reject

    engine = make_engine(tmp_path / "halt", strategy=FixedStrategy())
    engine.start()
    engine.step(MORNING)
    assert engine.account.positions_list()
    engine.risk.update_equity(engine.risk.day_start_equity * 0.97, MORNING)
    assert engine.risk.halted
    engine.step(MORNING)
    assert engine.account.positions_list() == []
    assert engine.account.closed[-1].exit_reason == "risk_halt"


def test_no_trading_on_holiday_weekend_or_outside_hours_and_preopen_waits(tmp_path):
    engine = make_engine(tmp_path)
    engine.start()
    engine.step(datetime(2026, 1, 26, 10, 0, tzinfo=IST))
    assert engine.session.phase == "holiday"
    assert engine.account.positions_list() == []
    engine.step(datetime(2026, 12, 12, 10, 0, tzinfo=IST))
    assert engine.session.phase == "closed"
    engine.step(datetime(2026, 12, 9, 16, 0, tzinfo=IST))
    assert engine.account.positions_list() == []
    preopen = datetime(2026, 12, 9, 9, 5, tzinfo=IST)
    engine.step(preopen)
    assert engine.session.phase == "preopen"
    assert engine.account.positions_list() == []
    engine.account.submit(
        OrderRequest("RELIANCE", "BUY", "MIS", "MARKET", 2, stop=2400, target=2800),
        "preopen",
        preopen,
        2500,
    )
    assert engine.account.positions_list() == []
    engine.step(datetime(2026, 12, 9, 9, 15, tzinfo=IST))
    assert len(engine.account.positions_list()) == 1
    with pytest.raises(MarketClosed):
        engine.account.submit(
            OrderRequest("RELIANCE", "BUY", "MIS", "MARKET", 1),
            "closed",
            datetime(2026, 12, 9, 16, 0, tzinfo=IST),
            2500,
        )


def test_mis_square_off_leaves_delivery_open(tmp_path):
    intraday = make_engine(tmp_path / "mis", product="MIS")
    intraday.start()
    intraday.step(MORNING)
    intraday.step(datetime(2026, 12, 9, 15, 16, tzinfo=IST))
    assert intraday.account.positions_list() == []
    assert intraday.account.closed[-1].exit_reason == "mis_square_off"

    delivery = make_engine(tmp_path / "cnc", product="CNC")
    delivery.start()
    delivery.step(MORNING)
    delivery.step(datetime(2026, 12, 9, 15, 16, tzinfo=IST))
    assert len(delivery.account.positions_list()) == 1
    assert delivery.account.positions_list()[0].product == "CNC"


def test_force_exit_respects_the_session(tmp_path):
    engine = make_engine(tmp_path)
    engine.start()
    engine.step(MORNING)
    trade_id = engine.account.positions_list()[0].trade_id
    closed = engine.force_exit("all", datetime(2026, 12, 9, 16, 0, tzinfo=IST))
    assert closed and "closed" in closed.lower()
    assert engine.account.positions_list()
    assert engine.force_exit(str(trade_id), MORNING) is None
    assert engine.account.positions_list() == []


def test_live_preflight_requires_a_successful_account_call(tmp_path):
    config = load_config("config/config.stocks.live.example.json")
    config.state_dir = str(tmp_path)
    config.api.password = "secretsecret"
    now = MORNING
    token_ok = save_oauth_token(
        tmp_path / "token.json",
        "daily",
        issued_at=now,
        is_extended=False,
    )
    extended = save_oauth_token(
        tmp_path / "extended.json",
        "extended",
        issued_at=now,
        is_extended=True,
        expires_at=datetime(2027, 12, 1, tzinfo=IST),
    )

    def blocked() -> None:
        raise UpstoxError(401, "no", code="UDAPI1221")

    report = run_stocks_preflight(
        config,
        environ={"TRADEMATE_STOCKS_LIVE_CONFIRM": "yes"},
        now=now,
        token=extended,
        account_check=blocked,
    )
    assert not report.ok
    assert STATIC_IP_MESSAGE in report.errors
    assert EXTENDED_LIVE_HINT in report.errors

    report = run_stocks_preflight(
        config,
        environ={},
        now=now,
        token=token_ok,
        account_check=lambda: None,
    )
    assert any("TRADEMATE_STOCKS_LIVE_CONFIRM" in error for error in report.errors)

    passed = run_stocks_preflight(
        config,
        environ={"TRADEMATE_STOCKS_LIVE_CONFIRM": "yes"},
        now=now,
        token=token_ok,
        account_check=lambda: None,
    )
    assert passed.ok
    warned = run_stocks_preflight(
        config,
        environ={"TRADEMATE_STOCKS_LIVE_CONFIRM": "yes"},
        now=now,
        token=extended,
        account_check=lambda: None,
    )
    assert warned.ok
    assert any("Extended tokens" in warning for warning in warned.warnings)

    paper = load_config("config/config.stocks.paper.json")
    assert run_stocks_preflight(paper, environ={}, now=now, token=None, account_check=None).ok


def test_build_paper_records_static_ip_and_still_serves(tmp_path):
    calls: list[str] = []

    def transport(method, url, headers, body, timeout):
        del method, headers, body, timeout
        calls.append(url)
        if "/user/profile" in url:
            return 401, b'{"errors":[{"errorCode":"UDAPI1221","message":"static ip"}]}'
        raise AssertionError(url)

    config = load_config("config/config.stocks.paper.json")
    config.state_dir = str(tmp_path)
    config.api.password = "secretsecret"
    config.api.jwt_secret_key = "jwt-secret-value"
    client = UpstoxClient("extended", transport=transport)
    engine = build_engine(config, client=client, probe=True, now=MORNING)
    assert engine.account_message == STATIC_IP_MESSAGE
    assert calls == ["https://api.upstox.com/v2/user/profile"]
    service = StockService(engine, "trademate", "secretsecret", "jwt-secret-value")
    raw = base64.b64encode(b"trademate:secretsecret").decode()
    status, body = service.handle("POST", "/api/v1/token/login", {"Authorization": f"Basic {raw}"}, b"")
    assert status == 200
    token = body["access_token"]
    status, shown = service.handle("GET", "/api/v1/show_config", {"Authorization": f"Bearer {token}"}, b"")
    assert status == 200
    assert shown["account_message"] == STATIC_IP_MESSAGE
    assert shown["dry_run"] is True
    assert shown["stake_currency"] == "INR"
    assert shown["placeholder_strategy"] is True
    status, balance = service.handle("GET", "/api/v1/balance", {"Authorization": f"Bearer {token}"}, b"")
    assert balance["stake"] == "INR"
    assert balance["total"] == 100000
    status, _ = service.handle("GET", "/api/v1/balance", {}, b"")
    assert status == 401


def test_server_refuses_a_public_bind(tmp_path):
    engine = make_engine(tmp_path)
    service = StockService(engine, "trademate", "secretsecret", "jwt-secret-value")
    with pytest.raises(ValueError):
        serve(engine, service, host="0.0.0.0", port=9)


def test_placeholder_backtest_and_trend_crossover():
    start = datetime(2026, 1, 1, tzinfo=IST)
    plan = [100.0] * 25 + [97.0] * 8 + [103 + i * 0.4 for i in range(15)]
    candles = [
        Candle(start + timedelta(days=i), price, price + 0.4, price - 0.4, price, 1_000)
        for i, price in enumerate(plan)
    ]
    closes = [candle.close for candle in candles]
    assert any(crossed_above(closes[: index + 1], 9, 21) for index in range(len(closes)))
    config = load_config("config/config.stocks.paper.json")
    result = run_backtest(candles, config, "RELIANCE", TrendStrategy())
    assert result.trades
    assert result.trades[0].costs > 0
    assert result.ending_equity != result.starting_equity


def test_upstox_requests_send_a_user_agent_and_cloudflare_1010_is_named():
    seen: list[dict[str, str]] = []

    def transport(method, url, headers, body, timeout):
        del method, body, timeout
        seen.append(headers)
        if "authorization/token" in url:
            return 200, b'{"access_token":"issued"}'
        return 401, b'{"status":"error","errors":[{"errorCode":"UDAPI100050","message":"Invalid token"}]}'

    client = UpstoxClient("token-value", transport=transport)
    with pytest.raises(UpstoxError):
        client.ltp(["NSE_EQ|INE002A01018"])
    issued = client.exchange_code(
        code="auth-code",
        client_id="app-key",
        client_secret="not-logged",
        redirect_uri="http://127.0.0.1:8082/callback",
    )
    assert issued["access_token"] == "issued"
    assert len(seen) == 2
    for headers in seen:
        assert headers["Accept"] == "application/json"
        assert headers["User-Agent"] == USER_AGENT
        assert headers["User-Agent"].startswith("TradeMate/")
    blocked = UpstoxError.from_body(403, "error code: 1010")
    assert blocked.cloudflare_blocked
    assert str(blocked) == CLOUDFLARE_MESSAGE
    html = UpstoxError.from_body(403, "<html>Cloudflare Error 1010 Access denied</html>")
    assert html.cloudflare_blocked


def test_cloudflare_block_marks_prices_offline(tmp_path):
    class Blocked:
        def ltp_symbols(self, symbols):
            del symbols
            raise UpstoxError.from_body(403, "error code: 1010")

        def candles(self, symbol, timeframe, limit):
            del symbol, timeframe, limit
            return []

    engine = make_engine(tmp_path, market=Blocked())
    engine.step(MORNING)
    assert engine.market_data == "offline"
    assert engine.account_message == CLOUDFLARE_MESSAGE
    assert engine.account.positions_list() == []


def test_stock_log_flushes_each_line(tmp_path):
    import logging

    path = tmp_path / "stocks.log"
    configure_stock_logging(path)
    log = logging.getLogger("trademate.stocks")
    try:
        log.info("price loop")
        assert "price loop" in path.read_text(encoding="utf-8")
    finally:
        for handler in list(log.handlers):
            handler.close()
            log.removeHandler(handler)


def test_instrument_master_parse_accepts_bod_rows():
    raw = json.dumps(
        [
            {"trading_symbol": "RELIANCE", "instrument_key": "NSE_EQ|INE002A01018", "instrument_type": "EQ", "exchange": "NSE", "segment": "NSE_EQ"},
            {"trading_symbol": "NIFTY", "instrument_key": "NSE_INDEX|Nifty 50", "instrument_type": "INDEX", "exchange": "NSE"},
        ]
    ).encode()
    found = parse_master(raw)
    assert found == {"RELIANCE": "NSE_EQ|INE002A01018"}
    book = InstrumentBook()
    assert book.key("RELIANCE") == SEED["RELIANCE"]
