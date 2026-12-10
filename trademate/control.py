"""Pause, resume, and the kill switch.

The kill switch flattens open positions and then stops the engine. On the
stock book that is a paper (or flagged live) market exit through the same
force-exit path the dashboard already uses. It does not change a risk limit.
"""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from datetime import datetime
from typing import Callable


def flatten_paper(engine, now: datetime) -> dict:
    """Exit every open position on a stock engine, then stop it."""
    opened = [pos.symbol for pos in engine.account.positions_list()]
    detail = None
    if opened:
        detail = engine.force_exit("all", now)
    engine.stop()
    left = [pos.symbol for pos in engine.account.positions_list()]
    return {
        "stopped": engine.state == "stopped",
        "flattened": [symbol for symbol in opened if symbol not in left],
        "remaining": left,
        "detail": detail,
    }


class EngineApi:
    """Small client for one local bot API. Passwords are not included in errors."""

    def __init__(
        self,
        name: str,
        base: str,
        username: str,
        password: str,
        opener: Callable[..., object] | None = None,
    ) -> None:
        self.name = name
        self.base = base.rstrip("/")
        self.username = username
        self.password = password
        self.opener = opener or urllib.request.urlopen
        self._token = ""

    def pause(self) -> str:
        status, body = self._request("POST", "/api/v1/stopbuy")
        if status >= 400:
            return f"{self.name}: pause refused ({status})"
        return f"{self.name}: paused"

    def resume(self) -> str:
        status, _body = self._request("POST", "/api/v1/start")
        if status >= 400:
            return f"{self.name}: resume refused ({status})"
        return f"{self.name}: running"

    def flatten_and_stop(self) -> str:
        status, body = self._request("POST", "/api/v1/forceexit", {"tradeid": "all"})
        detail = ""
        if status >= 400:
            message = _detail(body).lower()
            if status == 409 and ("not open" in message or "no open" in message):
                detail = ""
            elif "stopped" in message or status in {400, 502}:
                self._request("POST", "/api/v1/start")
                status, body = self._request("POST", "/api/v1/forceexit", {"tradeid": "all"})
                if status >= 400 and "not open" not in _detail(body).lower():
                    detail = _detail(body)
            else:
                detail = _detail(body)
        stop_status, _stop_body = self._request("POST", "/api/v1/stop")
        if stop_status >= 400:
            return f"{self.name}: stop refused ({stop_status})"
        if detail:
            return f"{self.name}: stopped; flatten: {detail}"
        return f"{self.name}: flattened and stopped"

    def ping(self) -> bool:
        try:
            status, _body = self._request("GET", "/api/v1/ping")
        except Exception:
            return False
        return status == 200

    def _request(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        if path != "/api/v1/token/login" and not self._token:
            self._login()
        status, payload = self._raw(method, path, body, bearer=bool(self._token))
        if status == 401 and path != "/api/v1/token/login":
            self._login()
            status, payload = self._raw(method, path, body, bearer=True)
        return status, payload

    def _login(self) -> None:
        status, payload = self._raw("POST", "/api/v1/token/login", None, basic=True)
        if status >= 400 or not isinstance(payload, dict):
            raise RuntimeError(f"{self.name} login failed ({status})")
        self._token = str(payload.get("access_token") or "")

    def _raw(
        self,
        method: str,
        path: str,
        body: dict | None,
        *,
        bearer: bool = False,
        basic: bool = False,
    ) -> tuple[int, dict]:
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if basic:
            raw = base64.b64encode(f"{self.username}:{self.password}".encode()).decode()
            headers["Authorization"] = f"Basic {raw}"
        elif bearer and self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        request = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with self.opener(request, timeout=20) as response:
                raw_body = response.read()
                status = getattr(response, "status", 200)
        except urllib.error.HTTPError as exc:
            raw_body = exc.read()
            status = exc.code
        text = raw_body.decode() if isinstance(raw_body, bytes) else ""
        try:
            payload = json.loads(text) if text else {}
        except json.JSONDecodeError:
            payload = {"detail": text[:180]}
        if not isinstance(payload, dict):
            payload = {"detail": payload}
        return status, payload


def _detail(body: dict) -> str:
    detail = body.get("detail") if isinstance(body, dict) else ""
    if isinstance(detail, str):
        return detail
    return str(detail or "")


class Heartbeat:
    """Alert once when an engine that was up stops answering."""

    def __init__(self) -> None:
        self.seen: dict[str, bool | None] = {"crypto": None, "stocks": None}

    def observe(self, engine: str, ok: bool) -> str | None:
        previous = self.seen.get(engine)
        self.seen[engine] = ok
        if previous is True and not ok:
            return f"TradeMate {engine} DISCONNECT\nThe engine did not answer."
        return None
