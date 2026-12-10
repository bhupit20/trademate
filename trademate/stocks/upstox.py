"""Thin client for the official Upstox REST API.

The calls match the current public API and the official
``upstox-python-sdk`` (``upstox_client``) methods:

- ``MarketQuoteApi.ltp`` / ``get_ltp`` → ``GET /v2/market-quote/ltp``
- ``MarketQuoteApi.get_full_market_quote`` → ``GET /v2/market-quote/quotes``
- ``HistoryV3Api.get_historical_candle_data1`` → ``GET /v3/historical-candle/...``
- ``HistoryV3Api.get_intra_day_candle_data`` → ``GET /v3/historical-candle/intraday/...``
- ``UserApi.get_profile`` → ``GET /v2/user/profile``
- ``UserApi.get_user_fund_margin`` → ``GET /v2/user/get-funds-and-margin``
- ``PortfolioApi.get_positions`` → ``GET /v2/portfolio/short-term-positions``
- ``PortfolioApi.get_holdings`` → ``GET /v2/portfolio/long-term-holdings``
- ``OrderApiV3.place_order`` → ``POST https://api-hft.upstox.com/v3/order/place``
- ``OrderApiV3.modify_order`` → ``PUT https://api-hft.upstox.com/v3/order/modify``
- ``OrderApiV3.cancel_order`` → ``DELETE https://api-hft.upstox.com/v3/order/cancel``
- ``OrderApi.get_order_book`` → ``GET /v2/order/retrieve-all``
- ``OrderApi.get_trade_history`` → ``GET /v2/order/trades/get-trades-for-day``
- token exchange → ``POST /v2/login/authorization/token``

Last-traded prices use the v2 quote route, which is the market-data call an
extended token can serve without account permission. Paper mode must not call
profile, funds, positions, or orders. ``UDAPI1221`` means the request IP is
not the static IP on the Upstox app.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Callable
from urllib.parse import quote, urlencode

from trademate import __version__

from . import EXTENDED_LIVE_HINT, STATIC_IP_MESSAGE

API = "https://api.upstox.com"
HFT = "https://api-hft.upstox.com"
AUTH_DIALOG = f"{API}/v2/login/authorization/dialog"
TOKEN_URL = f"{API}/v2/login/authorization/token"
USER_AGENT = f"TradeMate/{__version__} (+https://github.com/bhupit20/trademate)"
CLOUDFLARE_MESSAGE = (
    "Cloudflare blocked the Upstox request (error 1010: access denied). "
    "TradeMate sends its own user agent on every call. If this continues, Cloudflare is still refusing this network."
)

Transport = Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, bytes]]


class UpstoxError(Exception):
    def __init__(self, status: int, message: str, code: str | None = None, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.body = body

    @property
    def static_ip_blocked(self) -> bool:
        return self.code == "UDAPI1221"

    @property
    def cloudflare_blocked(self) -> bool:
        return self.code == "CF1010"

    @classmethod
    def from_body(cls, status: int, text: str) -> "UpstoxError":
        if is_cloudflare_block(status, text):
            return cls(status, CLOUDFLARE_MESSAGE, "CF1010", text)
        code = None
        message = text[:400] or f"Upstox HTTP {status}"
        try:
            payload = json.loads(text) if text else None
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            errors = payload.get("errors")
            if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                first = errors[0]
                code = str(first.get("errorCode") or first.get("error_code") or "") or None
                if first.get("message"):
                    message = str(first["message"])
            if not code and payload.get("errorCode"):
                code = str(payload["errorCode"])
        if code is None and "UDAPI1221" in text:
            code = "UDAPI1221"
        if code == "UDAPI1221":
            message = STATIC_IP_MESSAGE
        return cls(status, message, code, text)


def with_upstox_headers(headers: dict[str, str] | None) -> dict[str, str]:
    """Accept JSON and identify TradeMate. urllib's default agent is blocked by Cloudflare 1010."""
    out = dict(headers or {})
    lower = {key.lower() for key in out}
    if "accept" not in lower:
        out["Accept"] = "application/json"
    if "user-agent" not in lower:
        out["User-Agent"] = USER_AGENT
    return out


def is_cloudflare_block(status: int, text: str) -> bool:
    if status != 403 or not text:
        return False
    lowered = text.lower()
    if "1010" in text and ("cloudflare" in lowered or "access denied" in lowered or "error code" in lowered):
        return True
    return "error 1010" in lowered or "error code: 1010" in lowered


def urllib_transport(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, headers=with_upstox_headers(headers), method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def authorization_url(client_id: str, redirect_uri: str, state: str) -> str:
    query = urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": state,
        }
    )
    return f"{AUTH_DIALOG}?{query}"


def wire_product(product: str) -> str:
    name = product.upper()
    if name in {"I", "MIS"}:
        return "I"
    if name in {"D", "CNC"}:
        return "D"
    raise ValueError(f"product must be MIS or CNC, got {product}")


def display_product(product: str) -> str:
    name = product.upper()
    if name in {"I", "MIS"}:
        return "MIS"
    if name in {"D", "CNC"}:
        return "CNC"
    return name


class UpstoxClient:
    def __init__(self, access_token: str = "", transport: Transport | None = None) -> None:
        self.access_token = access_token
        self.transport = transport or urllib_transport

    def _call(
        self,
        method: str,
        url: str,
        *,
        json_body: dict | None = None,
        form: dict | None = None,
        auth: bool = True,
    ) -> dict:
        headers = with_upstox_headers({})
        body: bytes | None = None
        if auth:
            if not self.access_token:
                raise UpstoxError(401, "Upstox access token is missing.")
            headers["Authorization"] = f"Bearer {self.access_token}"
        if json_body is not None:
            body = json.dumps(json_body).encode()
            headers["Content-Type"] = "application/json"
        elif form is not None:
            body = urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        status, raw = self.transport(method, url, headers, body, 30)
        text = raw.decode("utf-8", errors="replace")
        if status >= 400:
            raise UpstoxError.from_body(status, text)
        if not text.strip():
            return {}
        payload = json.loads(text)
        if isinstance(payload, dict) and payload.get("status") == "error":
            raise UpstoxError.from_body(status or 400, text)
        return payload if isinstance(payload, dict) else {"data": payload}

    def ltp(self, instrument_keys: list[str]) -> dict[str, float]:
        """Last traded price via ``GET /v2/market-quote/ltp``. Keys map to price."""
        if not instrument_keys:
            return {}
        query = urlencode({"instrument_key": ",".join(instrument_keys)})
        payload = self._call("GET", f"{API}/v2/market-quote/ltp?{query}")
        return _prices(payload.get("data") or {})

    def quotes(self, instrument_keys: list[str]) -> dict[str, dict]:
        if not instrument_keys:
            return {}
        query = urlencode({"instrument_key": ",".join(instrument_keys)})
        payload = self._call("GET", f"{API}/v2/market-quote/quotes?{query}")
        data = payload.get("data") or {}
        return data if isinstance(data, dict) else {}

    def historical_candles(
        self,
        instrument_key: str,
        unit: str,
        interval: str,
        to_date: str,
        from_date: str,
    ) -> list[list]:
        key = quote(instrument_key, safe="")
        url = f"{API}/v3/historical-candle/{key}/{unit}/{interval}/{to_date}/{from_date}"
        payload = self._call("GET", url)
        candles = (payload.get("data") or {}).get("candles") or []
        return list(candles)

    def intraday_candles(self, instrument_key: str, unit: str, interval: str) -> list[list]:
        key = quote(instrument_key, safe="")
        url = f"{API}/v3/historical-candle/intraday/{key}/{unit}/{interval}"
        payload = self._call("GET", url)
        candles = (payload.get("data") or {}).get("candles") or []
        return list(candles)

    def get_profile(self) -> dict:
        return self._call("GET", f"{API}/v2/user/profile")

    def funds(self, segment: str = "SEC") -> dict:
        payload = self._call("GET", f"{API}/v2/user/get-funds-and-margin?segment={quote(segment)}")
        return payload.get("data") or {}

    def positions(self) -> list[dict]:
        payload = self._call("GET", f"{API}/v2/portfolio/short-term-positions")
        data = payload.get("data") or []
        return list(data) if isinstance(data, list) else []

    def holdings(self) -> list[dict]:
        payload = self._call("GET", f"{API}/v2/portfolio/long-term-holdings")
        data = payload.get("data") or []
        return list(data) if isinstance(data, list) else []

    def place_order(
        self,
        *,
        instrument_token: str,
        quantity: int,
        product: str,
        transaction_type: str,
        order_type: str = "MARKET",
        price: float = 0,
        trigger_price: float = 0,
        validity: str = "DAY",
        tag: str = "trademate",
        is_amo: bool = False,
        disclosed_quantity: int = 0,
    ) -> str:
        body: dict = {
            "quantity": int(quantity),
            "product": wire_product(product),
            "validity": validity,
            "price": price,
            "tag": tag,
            "instrument_token": instrument_token,
            "order_type": order_type,
            "transaction_type": transaction_type.upper(),
            "disclosed_quantity": disclosed_quantity,
            "trigger_price": trigger_price,
            "is_amo": is_amo,
        }
        if order_type in {"MARKET", "SL-M"}:
            body["market_protection"] = -1
        payload = self._call("POST", f"{HFT}/v3/order/place", json_body=body)
        return str((payload.get("data") or {}).get("order_id") or "")

    def modify_order(
        self,
        *,
        order_id: str,
        quantity: int,
        price: float,
        order_type: str,
        trigger_price: float = 0,
        validity: str = "DAY",
        disclosed_quantity: int = 0,
    ) -> str:
        body = {
            "order_id": order_id,
            "quantity": int(quantity),
            "validity": validity,
            "price": price,
            "order_type": order_type,
            "disclosed_quantity": disclosed_quantity,
            "trigger_price": trigger_price,
        }
        if order_type in {"MARKET", "SL-M"}:
            body["market_protection"] = -1
        payload = self._call("PUT", f"{HFT}/v3/order/modify", json_body=body)
        return str((payload.get("data") or {}).get("order_id") or order_id)

    def cancel_order(self, order_id: str) -> str:
        payload = self._call("DELETE", f"{HFT}/v3/order/cancel?order_id={quote(order_id)}")
        return str((payload.get("data") or {}).get("order_id") or order_id)

    def order_book(self) -> list[dict]:
        payload = self._call("GET", f"{API}/v2/order/retrieve-all")
        data = payload.get("data") or []
        return list(data) if isinstance(data, list) else []

    def trade_book(self) -> list[dict]:
        payload = self._call("GET", f"{API}/v2/order/trades/get-trades-for-day")
        data = payload.get("data") or []
        return list(data) if isinstance(data, list) else []

    def exchange_code(self, *, code: str, client_id: str, client_secret: str, redirect_uri: str) -> dict:
        return self._call(
            "POST",
            TOKEN_URL,
            form={
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
            auth=False,
        )


def _prices(data: dict) -> dict[str, float]:
    out: dict[str, float] = {}
    for key, value in data.items():
        if not isinstance(value, dict) or value.get("last_price") is None:
            continue
        price = float(value["last_price"])
        token = value.get("instrument_token")
        if isinstance(token, str) and token:
            out[token] = price
        text = str(key)
        out[text] = price
        if ":" in text and "|" not in text:
            out[text.replace(":", "|", 1)] = price
    return out


def probe_account(client: UpstoxClient) -> str:
    """Best-effort profile read. Paper mode keeps going when this fails.

    Returns the static-IP message when Upstox answers ``UDAPI1221``, otherwise
    an empty string. Market-data calls are not made here.
    """
    try:
        client.get_profile()
    except UpstoxError as exc:
        if exc.static_ip_blocked:
            return STATIC_IP_MESSAGE
        if exc.cloudflare_blocked:
            return str(exc)
        return ""
    except Exception:
        return ""
    return ""


def account_failure_text(exc: UpstoxError, *, extended: bool | None = None) -> tuple[str, ...]:
    """Lines for a failed live account check. The static-IP line is verbatim."""
    if exc.static_ip_blocked:
        lines = [STATIC_IP_MESSAGE, EXTENDED_LIVE_HINT]
        return tuple(lines)
    if extended:
        return (
            "Upstox rejected the account check for this extended token.",
            EXTENDED_LIVE_HINT,
        )
    return ("Upstox rejected the account check. Run trademate-cli stocks login from the registered static IP.",)
