"""Loopback service for Telegram commands and webhook signals.

Binds to 127.0.0.1:8083. The dashboard proxies ``/signals-api`` here. Engines
keep trading when this process is not running; they only lose commands, the
webhook, and the scheduled summaries.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .control import EngineApi, Heartbeat
from .pnl import format_pnl_lines
from .signals import SignalService
from .telegram import (
    IST,
    CommandSession,
    Notifier,
    digest_due,
    format_digest,
    format_signal,
    load_settings,
)

logger = logging.getLogger("trademate.bridge")
_LOCAL = {"127.0.0.1", "localhost", "::1"}
_STARTED = False


class Bridge:
    def __init__(
        self,
        *,
        secret: str,
        notifier: Notifier | None = None,
        signals: SignalService | None = None,
        session: CommandSession | None = None,
        engines: dict[str, EngineApi] | None = None,
        now=None,
    ) -> None:
        settings = load_settings()
        self.notifier = notifier or Notifier(settings)
        self.signals = signals or SignalService(
            secret,
            executor=self._execute,
            live_allowed=os.environ.get("TRADEMATE_WEBHOOK_LIVE") == "yes",
            approval_above=_approval_map(settings),
            approval_timeout_seconds=settings.approval_timeout_seconds if settings else 300,
            path=Path("user_data/trademate/signals.json"),
        )
        chat = settings.chat_id if settings else ""
        self.session = session or CommandSession(chat)
        self.engines = engines or {}
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._sent: set[str] = set()
        self.heartbeat = Heartbeat()
        self._was_up = {"crypto": False, "stocks": False}

    def webhook(self, payload: dict) -> tuple[int, dict]:
        now = self._now()
        context = self._context(str(payload.get("engine") or ""))
        result = self.signals.submit(
            payload,
            now=now,
            risk=context.get("risk"),
            entry=context.get("entry"),
            positions=context.get("positions"),
            dry_run=context.get("dry_run", True),
        )
        self.notifier.send(format_signal(result))
        public = {key: value for key, value in result.items() if key != "secret"}
        return int(result.get("http") or 200), public

    def command(self, chat_id: object, text: str) -> str | None:
        now = self._now()
        reply = self.session.handle(chat_id, text, now)
        if reply is None:
            return None
        if reply.action == "kill":
            lines = [engine.flatten_and_stop() for engine in self.engines.values()]
            text_out = "\n".join(lines) or "No engine is configured."
        elif reply.action == "pause":
            text_out = self._each(reply.engine, "pause")
        elif reply.action == "resume":
            text_out = self._each(reply.engine, "resume")
        elif reply.action == "approve":
            text_out = self._approve(reply.approval_id or "", now)
        elif reply.action == "status":
            text_out = self._status()
        elif reply.action == "pnl":
            text_out = self._pnl_text()
        elif reply.action == "positions":
            text_out = self._positions_text()
        else:
            text_out = reply.text
        self.notifier.send(text_out)
        return text_out

    def signals_document(self) -> dict:
        rows = []
        for row in reversed(self.signals.log[-200:]):
            rows.append({key: value for key, value in row.items() if key != "secret"})
        return {"signals": rows}

    def sweep(self) -> None:
        now = self._now()
        for record in self.signals.expire(now):
            self.notifier.send(format_signal(record))
        for key in digest_due(now, self._sent):
            self._sent.add(key)
            if key.startswith("weekly"):
                title = "weekly summary"
                reports = self._reports()
            elif key.startswith("stocks"):
                title = "stocks daily summary"
                reports = [row for row in self._reports() if row.get("engine") == "stocks"]
            else:
                title = "crypto daily summary"
                reports = [row for row in self._reports() if row.get("engine") == "crypto"]
            self.notifier.send(format_digest(title, reports))
        for name, engine in self.engines.items():
            ok = False
            try:
                ok = engine.ping()
            except Exception:
                ok = False
            message = self.heartbeat.observe(name, ok)
            if message:
                self.notifier.send(message)

    def dispatch(self, method: str, path: str, body: bytes) -> tuple[int, dict]:
        route = path.split("?", 1)[0].rstrip("/") or "/"
        if method == "GET" and route == "/api/v1/ping":
            return 200, {"status": "pong"}
        if method == "GET" and route == "/api/v1/trademate/signals":
            return 200, self.signals_document()
        if method == "POST" and route == "/webhook/signal":
            try:
                payload = json.loads(body.decode() or "{}")
            except json.JSONDecodeError:
                return 400, {"detail": "Expected JSON."}
            if not isinstance(payload, dict):
                return 400, {"detail": "Expected a JSON object."}
            return self.webhook(payload)
        return 404, {"detail": "Not found"}

    def _each(self, which: str | None, action: str) -> str:
        names = list(self.engines) if which in {None, "", "all"} else [which]
        lines = []
        for name in names:
            engine = self.engines.get(name or "")
            if engine is None:
                lines.append(f"{name}: not configured")
                continue
            try:
                lines.append(engine.pause() if action == "pause" else engine.resume())
            except Exception as exc:
                lines.append(f"{name}: {exc}")
        return "\n".join(lines) or "No engine is configured."

    def _approve(self, approval_id: str, now: datetime) -> str:
        from .telegram import ApprovalStore, load_settings

        settings = load_settings()
        if approval_id.startswith("a") and settings is not None:
            store = ApprovalStore(Path("user_data/trademate/approvals.json"), settings.approval_timeout_seconds)
            item = store.approve(approval_id, now)
            if item is not None:
                return f"Approved {item.id} for {item.engine} {item.symbol}. The next loop may enter."
            return f"{approval_id} is not a pending approval."
        context = {}
        record = next((row for row in self.signals.log if row.get("id") == approval_id), None)
        if record:
            context = self._context(str(record.get("engine") or ""))
        updated = self.signals.approve(
            approval_id,
            now,
            risk=context.get("risk"),
            entry=context.get("entry"),
            positions=context.get("positions"),
            dry_run=context.get("dry_run", True),
        )
        if updated is None:
            return f"No signal {approval_id}."
        self.notifier.send(format_signal(updated))
        return f"{updated['id']} {updated['status']}: {updated['reason']}"

    def _status(self) -> str:
        lines = ["TradeMate status"]
        if not self.engines:
            lines.append("No engine client is configured.")
        for engine in self.engines.values():
            try:
                status, body = engine._request("GET", "/api/v1/show_config")
            except Exception as exc:
                lines.append(f"{engine.name}: unreachable ({exc})")
                continue
            if status >= 400:
                lines.append(f"{engine.name}: HTTP {status}")
                continue
            state = body.get("state") or "unknown"
            mode = "PAPER" if body.get("dry_run", True) is not False else "LIVE"
            lines.append(f"{engine.name}: {state} {mode}")
        return "\n".join(lines)

    def _positions_text(self) -> str:
        lines = ["TradeMate positions"]
        empty = True
        for engine in self.engines.values():
            try:
                status, body = engine._request("GET", "/api/v1/status")
            except Exception as exc:
                lines.append(f"{engine.name}: unreachable ({exc})")
                continue
            rows = body if isinstance(body, list) else body.get("trades") or body.get("positions") or []
            if status >= 400 or not isinstance(rows, list) or not rows:
                lines.append(f"{engine.name}: none")
                continue
            empty = False
            for row in rows:
                if isinstance(row, dict):
                    lines.append(f"{engine.name} {row.get('pair')} qty {row.get('amount')}")
        if empty and len(lines) == 1:
            lines.append("No open positions.")
        return "\n".join(lines)

    def _pnl_text(self) -> str:
        reports = self._reports()
        if not reports:
            return "TradeMate P&L\nNo engine reported a book."
        return format_digest("P&L", reports)

    def _reports(self) -> list[dict]:
        reports = []
        for engine in self.engines.values():
            try:
                status, body = engine._request("GET", "/api/v1/trademate/pnl")
            except Exception:
                continue
            if status >= 400 or not isinstance(body, dict):
                continue
            body = dict(body)
            body["engine"] = engine.name
            reports.append(body)
        return reports

    def _context(self, engine: str) -> dict:
        """Best-effort price and risk. Missing data defers the check to the engine."""
        return {"dry_run": True, "risk": None, "entry": None, "positions": None}

    def _execute(self, request, decision, entry) -> str | None:
        engine = self.engines.get(request.engine)
        if engine is None:
            return f"{request.engine} engine is not configured"
        if request.side == "sell":
            symbol = request.symbol
            status, body = engine._request("GET", "/api/v1/status")
            rows = body if isinstance(body, list) else []
            trade_id = None
            if status < 400 and isinstance(rows, list):
                for row in rows:
                    pair = str(row.get("pair") or "")
                    if pair.split("/")[0] == symbol or pair == symbol:
                        trade_id = row.get("trade_id")
                        break
            if trade_id is None:
                return "no open position to sell"
            status, body = engine._request("POST", "/api/v1/forceexit", {"tradeid": str(trade_id)})
            if status >= 400:
                return _detail(body) or f"exit refused ({status})"
            return None
        payload = {
            "pair": request.pair,
            "side": "long",
            "stop": request.stop,
            "target": request.target,
            "entry_tag": "webhook",
        }
        if request.product:
            payload["product"] = request.product
        if decision is not None and decision.notional:
            payload["stakeamount"] = decision.notional
        status, body = engine._request("POST", "/api/v1/forceenter", payload)
        if status >= 400:
            return _detail(body) or f"entry refused ({status})"
        _remember_levels(request.pair, request.stop, request.target)
        return None


def _detail(body: dict) -> str:
    detail = body.get("detail") if isinstance(body, dict) else ""
    return detail if isinstance(detail, str) else str(detail or "")


def _approval_map(settings) -> dict[str, float]:
    if settings is None:
        return {}
    found = {}
    if settings.approval_crypto is not None:
        found["crypto"] = settings.approval_crypto
    if settings.approval_stocks is not None:
        found["stocks"] = settings.approval_stocks
    return found


def _remember_levels(pair: str, stop: float, target: float) -> None:
    path = Path("user_data/trademate/webhook_levels.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        current = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, json.JSONDecodeError):
        current = {}
    if not isinstance(current, dict):
        current = {}
    current[pair] = {"stop": stop, "target": target, "ts": datetime.now(timezone.utc).isoformat()}
    path.write_text(json.dumps(current), encoding="utf-8")


def _credentials() -> dict[str, tuple[str, str]]:
    crypto_user = os.environ.get("TRADEMATE_API_USERNAME", "")
    crypto_pass = os.environ.get("TRADEMATE_API_PASSWORD", "")
    local = Path("config/config.local.json")
    if local.is_file() and (not crypto_user or not crypto_pass):
        try:
            payload = json.loads(local.read_text(encoding="utf-8"))
            api = payload.get("api_server") if isinstance(payload, dict) else {}
            if isinstance(api, dict):
                crypto_user = crypto_user or str(api.get("username") or "")
                crypto_pass = crypto_pass or str(api.get("password") or "")
        except (OSError, json.JSONDecodeError):
            pass
    stocks_user = os.environ.get("TRADEMATE_STOCKS_API_USERNAME", "")
    stocks_pass = os.environ.get("TRADEMATE_STOCKS_API_PASSWORD", "")
    login = Path("config/stocks-api-login.txt")
    if login.is_file():
        data = {}
        for line in login.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                key, value = line.split("=", 1)
                data[key.strip()] = value.strip()
        stocks_user = stocks_user or data.get("username", "")
        stocks_pass = stocks_pass or data.get("password", "")
    return {"crypto": (crypto_user, crypto_pass), "stocks": (stocks_user, stocks_pass)}


def build_bridge() -> Bridge:
    secret = os.environ.get("TRADEMATE_WEBHOOK_SECRET", "")
    creds = _credentials()
    engines = {}
    crypto_user, crypto_pass = creds["crypto"]
    if crypto_user and crypto_pass:
        engines["crypto"] = EngineApi("crypto", "http://127.0.0.1:8080", crypto_user, crypto_pass)
    stocks_user, stocks_pass = creds["stocks"]
    if stocks_user and stocks_pass:
        engines["stocks"] = EngineApi("stocks", "http://127.0.0.1:8081", stocks_user, stocks_pass)
    bridge = Bridge(secret=secret, engines=engines)
    # The default SignalService was built before engines existed. Point it at this bridge.
    bridge.signals.executor = bridge._execute
    return bridge


def make_handler(bridge: Bridge):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args) -> None:
            return

        def _dispatch(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(length) if length else b""
            status, payload = bridge.dispatch(self.command, self.path, body)
            raw = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            origin = self.headers.get("Origin", "")
            if origin.startswith("http://127.0.0.1:") or origin.startswith("http://localhost:"):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-TradeMate-Authorization")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.end_headers()
            if self.command != "HEAD" and raw:
                self.wfile.write(raw)

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            origin = self.headers.get("Origin", "")
            if origin.startswith("http://127.0.0.1:") or origin.startswith("http://localhost:"):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-TradeMate-Authorization")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = _dispatch
        do_POST = _dispatch
        do_HEAD = _dispatch

    return Handler


def serve(bridge: Bridge, host: str = "127.0.0.1", port: int = 8083) -> None:
    if host not in _LOCAL:
        raise ValueError("The alerts service only binds to loopback.")
    httpd = ThreadingHTTPServer((host, port), make_handler(bridge))
    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            try:
                bridge.sweep()
            except Exception:
                logger.warning("Alert sweep failed")
            _poll_telegram(bridge, stop)
            stop.wait(1)

    worker = threading.Thread(target=loop, name="trademate-alerts", daemon=True)
    worker.start()
    print(f"TradeMate alerts at http://{host}:{port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nTradeMate alerts stopped.")
    finally:
        stop.set()
        httpd.server_close()


def _poll_telegram(bridge: Bridge, stop: threading.Event) -> None:
    settings = bridge.notifier.settings
    if settings is None or not settings.token or not settings.chat_id:
        stop.wait(2)
        return
    offset = getattr(bridge, "_offset", 0)
    url = f"https://api.telegram.org/bot{settings.token}/getUpdates"
    payload = json.dumps({"offset": offset, "timeout": 1}).encode()
    request = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            body = json.loads(response.read().decode() or "{}")
    except Exception as exc:
        from .telegram import redact

        logger.warning("Telegram poll failed: %s", redact(str(exc), settings.token))
        return
    for update in body.get("result") or []:
        offset = int(update.get("update_id") or offset) + 1
        message = update.get("message") or {}
        chat = (message.get("chat") or {}).get("id")
        text = message.get("text") or ""
        if text:
            try:
                bridge.command(chat, text)
            except Exception:
                logger.warning("Telegram command failed")
    bridge._offset = offset


def maybe_start() -> None:
    """Start the alerts port when a token or a webhook secret is configured."""
    global _STARTED
    if _STARTED:
        return
    settings = load_settings()
    secret = os.environ.get("TRADEMATE_WEBHOOK_SECRET", "")
    if (settings is None or not settings.token) and not secret:
        return
    try:
        bridge = build_bridge()
        httpd = ThreadingHTTPServer(("127.0.0.1", 8083), make_handler(bridge))
    except OSError:
        _STARTED = True
        return
    thread = threading.Thread(target=httpd.serve_forever, name="trademate-alerts", daemon=True)
    thread.start()

    def loop() -> None:
        while True:
            try:
                bridge.sweep()
            except Exception:
                logger.warning("Alert sweep failed")
            stop = threading.Event()
            _poll_telegram(bridge, stop)
            stop.wait(1)

    threading.Thread(target=loop, name="trademate-alerts-poll", daemon=True).start()
    _STARTED = True
    print("TradeMate alerts at http://127.0.0.1:8083", flush=True)


def main(argv: list[str] | None = None) -> int:
    del argv
    bridge = build_bridge()
    try:
        serve(bridge)
    except OSError:
        print("TradeMate alerts is already listening on 127.0.0.1:8083")
        return 0
    return 0
