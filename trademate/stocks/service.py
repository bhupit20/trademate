"""JSON API that matches the dashboard routes the crypto bot already serves.

Authentication is HTTP Basic on ``/api/v1/token/login`` and a bearer token
afterwards, same shape as the crypto API. The process binds to loopback.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import datetime
from typing import Callable
from urllib.parse import parse_qs, urlparse

from .calendar import IST
from .engine import StockEngine
from .strategy import PLACEHOLDER

_ACCESS_TTL = 8 * 60 * 60
_REFRESH_TTL = 7 * 24 * 60 * 60


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def issue_token(secret: str, subject: str, kind: str, ttl: int) -> str:
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64(
        json.dumps({"sub": subject, "typ": kind, "exp": int(time.time()) + ttl}, separators=(",", ":")).encode()
    )
    signature = hmac.new(secret.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64(signature)}"


def read_token(secret: str, token: str, kind: str) -> str | None:
    try:
        header, payload, signature = token.split(".")
        expected = hmac.new(secret.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(_b64d(signature), expected):
            return None
        body = json.loads(_b64d(payload))
    except (ValueError, json.JSONDecodeError):
        return None
    if body.get("typ") != kind or int(body.get("exp") or 0) < time.time():
        return None
    subject = body.get("sub")
    return str(subject) if subject else None


def _same(left: str, right: str) -> bool:
    return hmac.compare_digest(hashlib.sha256(left.encode()).digest(), hashlib.sha256(right.encode()).digest())


class StockService:
    def __init__(
        self,
        engine: StockEngine,
        username: str,
        password: str,
        jwt_secret: str,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not username or not password or not jwt_secret:
            raise ValueError("The stock API needs a username, password, and jwt secret.")
        self.engine = engine
        self.username = username
        self.password = password
        self.jwt_secret = jwt_secret
        self.clock = clock or (lambda: datetime.now(IST))

    def handle(self, method: str, target: str, headers: dict[str, str], body: bytes) -> tuple[int, dict | list]:
        parsed = urlparse(target)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        if method == "POST" and path == "/api/v1/token/login":
            return self._login(headers)
        if method == "POST" and path == "/api/v1/token/refresh":
            return self._refresh(headers)
        user = self._bearer(headers)
        if user is None:
            return 401, {"detail": "Unauthorized"}
        if method == "GET" and path == "/api/v1/ping":
            return 200, {"status": "pong"}
        if method == "GET" and path == "/api/v1/show_config":
            return 200, self._config()
        if method == "GET" and path == "/api/v1/balance":
            return 200, self._balance()
        if method == "GET" and path == "/api/v1/status":
            return 200, self._open_trades()
        if method == "GET" and path == "/api/v1/trades":
            return 200, {"trades": self._closed_trades(), "trades_count": len(self._closed_trades())}
        if method == "GET" and path == "/api/v1/daily":
            return 200, self._daily()
        if method == "GET" and path == "/api/v1/whitelist":
            return 200, {"whitelist": [f"{symbol}/INR" for symbol in self.engine.config.watchlist]}
        if method == "GET" and path == "/api/v1/orders":
            return 200, {"orders": self._open_orders()}
        if method == "GET" and path == "/api/v1/trademate/risk":
            return 200, self._risk()
        if method == "GET" and path == "/api/v1/trademate/pnl":
            return 200, self._pnl()
        if method == "GET" and path == "/api/v1/pair_candles":
            pair = (query.get("pair") or [""])[0]
            timeframe = (query.get("timeframe") or [self.engine.config.timeframe])[0]
            limit = int((query.get("limit") or ["200"])[0] or 200)
            return 200, self._candles(pair, timeframe, limit)
        if method == "POST" and path == "/api/v1/start":
            self.engine.start()
            return 200, {"status": "running"}
        if method == "POST" and path == "/api/v1/stopbuy":
            self.engine.pause()
            return 200, {"status": "paused"}
        if method == "POST" and path == "/api/v1/stop":
            self.engine.stop()
            return 200, {"status": "stopped"}
        if method == "POST" and path == "/api/v1/forceexit":
            return self._force_exit(body)
        if method == "POST" and path == "/api/v1/forceenter":
            return self._force_enter(body)
        return 404, {"detail": "Not found"}

    def _login(self, headers: dict[str, str]) -> tuple[int, dict]:
        header = _header(headers, "Authorization")
        if not header.startswith("Basic "):
            return 401, {"detail": "Unauthorized"}
        try:
            decoded = base64.b64decode(header.split(" ", 1)[1]).decode()
        except (ValueError, UnicodeDecodeError):
            return 401, {"detail": "Unauthorized"}
        username, _, password = decoded.partition(":")
        if not (_same(username, self.username) and _same(password, self.password)):
            return 401, {"detail": "Unauthorized"}
        return 200, {
            "access_token": issue_token(self.jwt_secret, username, "access", _ACCESS_TTL),
            "refresh_token": issue_token(self.jwt_secret, username, "refresh", _REFRESH_TTL),
        }

    def _refresh(self, headers: dict[str, str]) -> tuple[int, dict]:
        header = _header(headers, "Authorization")
        token = header[7:] if header.startswith("Bearer ") else ""
        subject = read_token(self.jwt_secret, token, "refresh")
        if subject != self.username:
            return 401, {"detail": "Unauthorized"}
        return 200, {"access_token": issue_token(self.jwt_secret, subject, "access", _ACCESS_TTL)}

    def _bearer(self, headers: dict[str, str]) -> str | None:
        header = _header(headers, "Authorization")
        if not header.startswith("Bearer "):
            return None
        return read_token(self.jwt_secret, header[7:], "access")

    def _config(self) -> dict:
        engine = self.engine
        cfg = engine.config
        session = engine.session
        return {
            "dry_run": cfg.dry_run,
            "state": engine.state,
            "stake_currency": "INR",
            "bot_name": "TradeMate Stocks",
            "strategy": cfg.strategy,
            "exchange": "upstox",
            "timeframe": cfg.timeframe,
            "runmode": "dry_run" if cfg.dry_run else "live",
            "market_status": session.phase if session.phase != "regular" else "open",
            "market_label": session.label,
            "market_data": engine.market_data,
            "placeholder_strategy": bool(getattr(engine.strategy, "placeholder", PLACEHOLDER)),
            "force_entry_enable": cfg.force_entry_enable,
            "account_message": engine.account_message or None,
            "token_source": engine.token_source or None,
            "token_extended": engine.token_extended,
            "product": cfg.product,
        }

    def _balance(self) -> dict:
        engine = self.engine
        prices = engine.prices
        equity = engine.account.equity(prices)
        rows = [
            {
                "currency": "INR",
                "free": engine.account.cash,
                "balance": engine.account.cash,
                "used": 0.0,
                "est_stake": engine.account.cash,
                "stake": "INR",
            }
        ]
        for pos in engine.account.positions_list():
            mark = prices.get(pos.symbol, pos.entry)
            rows.append(
                {
                    "currency": pos.symbol,
                    "free": pos.quantity,
                    "balance": pos.quantity,
                    "used": 0,
                    "est_stake": mark * pos.quantity,
                    "stake": "INR",
                }
            )
        return {
            "currencies": rows,
            "total": equity,
            "stake": "INR",
            "symbol": "INR",
            "starting_capital": engine.account.starting_capital,
            "note": "Paper ledger" if engine.config.dry_run else "Upstox",
        }

    def _open_trades(self) -> list[dict]:
        views = []
        for pos in self.engine.account.positions_list():
            mark = self.engine.prices.get(pos.symbol, pos.entry)
            gross = (mark - pos.entry) * pos.quantity - pos.costs_in
            stake = pos.entry * pos.quantity
            ratio = gross / stake if stake else 0.0
            views.append(
                {
                    "trade_id": pos.trade_id,
                    "pair": pos.pair,
                    "is_open": True,
                    "amount": pos.quantity,
                    "stake_amount": round(stake, 2),
                    "open_rate": pos.entry,
                    "close_rate": None,
                    "current_rate": mark,
                    "profit_ratio": ratio,
                    "profit_pct": ratio * 100,
                    "profit_abs": gross,
                    "open_date": pos.opened_at,
                    "close_date": None,
                    "exit_reason": None,
                    "stop_loss_abs": pos.stop,
                    "product": pos.product,
                    "orders": [order for order in self._order_rows() if order["pair"] == pos.pair and order["is_open"]],
                }
            )
        return views

    def _closed_trades(self) -> list[dict]:
        rows = []
        for trade in self.engine.account.closed:
            stake = trade.entry * trade.quantity
            ratio = trade.profit_abs / stake if stake else 0.0
            rows.append(
                {
                    "trade_id": trade.trade_id,
                    "pair": trade.pair,
                    "is_open": False,
                    "amount": trade.quantity,
                    "stake_amount": round(stake, 2),
                    "open_rate": trade.entry,
                    "close_rate": trade.exit,
                    "profit_ratio": ratio,
                    "profit_pct": trade.profit_pct,
                    "profit_abs": trade.profit_abs,
                    "open_date": trade.opened_at,
                    "close_date": trade.closed_at,
                    "exit_reason": trade.exit_reason,
                    "product": trade.product,
                    "stop_loss_abs": trade.stop,
                }
            )
        return rows

    def _open_orders(self) -> list[dict]:
        return [row for row in self._order_rows() if row["is_open"]]

    def _order_rows(self) -> list[dict]:
        rows = []
        for order in self.engine.account.orders:
            rows.append(
                {
                    "pair": order.pair,
                    "order_id": order.order_id,
                    "status": order.status,
                    "amount": order.quantity,
                    "filled": order.filled,
                    "remaining": order.quantity - order.filled,
                    "safe_price": order.average_price or order.limit_price,
                    "price": order.limit_price,
                    "ft_order_side": order.side.lower(),
                    "order_type": order.order_type.lower(),
                    "is_open": order.is_open,
                    "order_date": order.created_at,
                    "ft_is_entry": order.side.upper() == "BUY",
                    "product": order.product,
                }
            )
        return rows

    def _daily(self) -> dict:
        buckets: dict[str, dict] = {}
        for trade in self.engine.account.closed:
            day = (trade.closed_at or "")[:10]
            if not day:
                continue
            row = buckets.setdefault(day, {"date": day, "abs_profit": 0.0, "trade_count": 0})
            row["abs_profit"] += trade.profit_abs
            row["trade_count"] += 1
        start = self.engine.account.starting_capital or 1
        data = []
        for day in sorted(buckets):
            row = buckets[day]
            data.append(
                {
                    "date": day,
                    "abs_profit": row["abs_profit"],
                    "rel_profit": row["abs_profit"] / start,
                    "trade_count": row["trade_count"],
                    "starting_balance": start,
                }
            )
        return {"data": data, "stake_currency": "INR", "fiat_display_currency": "INR"}

    def _risk(self) -> dict:
        risk = self.engine.risk
        cfg = risk.cfg
        deployed = sum(self.engine.account.notionals().values())
        base = risk.sizing_equity()
        return {
            "active": True,
            "state_found": True,
            "halted": risk.halted,
            "halt_reason": risk.halt_reason,
            "bot_state": self.engine.state,
            "equity": risk.equity,
            "sizing_equity": base,
            "day_start_equity": risk.day_start_equity,
            "week_start_equity": risk.week_start_equity,
            "daily_loss_pct": risk.daily_loss_pct,
            "weekly_loss_pct": risk.weekly_loss_pct,
            "daily_loss_limit_pct": cfg.max_daily_loss_pct,
            "weekly_loss_limit_pct": cfg.max_weekly_loss_pct,
            "deployed": deployed,
            "deployed_pct": (deployed / base) if base else None,
            "max_deployed_pct": cfg.max_deployed_pct,
            "open_positions": len(self.engine.account.positions_list()),
            "max_open_positions": cfg.max_open_positions,
            "max_asset_exposure_pct": cfg.max_asset_exposure_pct,
            "risk_per_trade_pct": cfg.risk_per_trade_pct,
            "min_reward_risk": cfg.min_reward_risk,
            "remaining_daily_budget": risk.remaining_daily_budget(),
            "max_capital_quote": cfg.max_capital_quote,
            "day_key": risk.day_key,
            "week_key": risk.week_key,
            "dry_run": self.engine.config.dry_run,
            "stake_currency": "INR",
            "error": None,
        }

    def _pnl(self) -> dict:
        from trademate.pnl import Leg, stock_pnl

        legs = [
            Leg(trade.product, trade.quantity, trade.entry, trade.exit, trade.costs)
            for trade in self.engine.account.closed
        ]
        unrealized = 0.0
        for pos in self.engine.account.positions_list():
            mark = self.engine.prices.get(pos.symbol, pos.entry)
            unrealized += (mark - pos.entry) * pos.quantity - pos.costs_in
        report = stock_pnl(legs, unrealized_gross=unrealized).to_dict()
        report["dry_run"] = self.engine.config.dry_run
        return report

    def _candles(self, pair: str, timeframe: str, limit: int) -> dict:
        symbol = pair.split("/")[0].upper()
        try:
            candles = self.engine.market.candles(symbol, timeframe, limit)
        except Exception:
            candles = []
        columns = ["date", "open", "high", "low", "close", "volume", "__date_ts"]
        data = []
        for candle in candles:
            moment = candle.time.astimezone(IST)
            data.append(
                [
                    moment.isoformat(),
                    candle.open,
                    candle.high,
                    candle.low,
                    candle.close,
                    candle.volume,
                    int(moment.timestamp() * 1000),
                ]
            )
        return {"columns": columns, "data": data, "pair": pair, "timeframe": timeframe}

    def _force_enter(self, body: bytes) -> tuple[int, dict]:
        try:
            payload = json.loads(body.decode() or "{}")
        except json.JSONDecodeError:
            return 400, {"detail": "Expected JSON."}
        side = str(payload.get("side") or "long").lower()
        if side not in {"long", "buy"}:
            return 400, {"detail": "TradeMate stocks are long-only."}
        pair = str(payload.get("pair") or payload.get("symbol") or "")
        symbol = pair.split("/")[0].strip().upper()
        if not symbol:
            return 400, {"detail": "pair is required"}
        stop = payload.get("stop") if payload.get("stop") is not None else payload.get("sl")
        target = payload.get("target") if payload.get("target") is not None else payload.get("tp")
        product = payload.get("product")
        message = self.engine.force_entry(
            symbol,
            self.clock(),
            stop=float(stop) if stop is not None else None,
            target=float(target) if target is not None else None,
            product=str(product) if product else None,
        )
        if message:
            status = 403 if message.startswith("Force entry is refused in live") else 409
            return status, {"detail": message}
        positions = [pos for pos in self.engine.account.positions_list() if pos.symbol == symbol]
        quantity = positions[-1].quantity if positions else None
        return 200, {"status": "ok", "pair": f"{symbol}/INR", "quantity": quantity}

    def _force_exit(self, body: bytes) -> tuple[int, dict]:
        try:
            payload = json.loads(body.decode() or "{}")
        except json.JSONDecodeError:
            payload = {}
        trade_id = str(payload.get("tradeid") or payload.get("trade_id") or "")
        if not trade_id:
            return 400, {"detail": "tradeid is required"}
        message = self.engine.force_exit(trade_id, self.clock())
        if message:
            return 409, {"detail": message}
        return 200, {"status": "ok"}


def _header(headers: dict[str, str], name: str) -> str:
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return ""
