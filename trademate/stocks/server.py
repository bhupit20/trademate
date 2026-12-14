"""Loopback HTTP server for the stock engine."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .engine import StockEngine
from .service import StockService

_LOCAL = {"127.0.0.1", "localhost", "::1"}


def make_handler(service: StockService):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args) -> None:
            return

        def _dispatch(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(length) if length else b""
            headers = {key: value for key, value in self.headers.items()}
            if self.command == "OPTIONS":
                self._cors(204, b"")
                return
            status, payload = service.handle(self.command, self.path, headers, body)
            raw = json.dumps(payload).encode()
            self._cors(status, raw)

        def _cors(self, status: int, raw: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            origin = self.headers.get("Origin", "")
            if origin.startswith("http://127.0.0.1:") or origin.startswith("http://localhost:"):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-TradeMate-Authorization")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.end_headers()
            if self.command != "HEAD" and raw:
                self.wfile.write(raw)

        do_GET = _dispatch
        do_POST = _dispatch
        do_DELETE = _dispatch
        do_OPTIONS = _dispatch
        do_HEAD = _dispatch

    return Handler


def serve(engine: StockEngine, service: StockService, host: str = "127.0.0.1", port: int = 8081) -> None:
    if host not in _LOCAL:
        raise ValueError("The stock API only binds to loopback.")
    httpd = ThreadingHTTPServer((host, port), make_handler(service))
    stop = threading.Event()

    def loop() -> None:
        from .calendar import IST
        from datetime import datetime

        while not stop.is_set():
            try:
                engine.step(datetime.now(IST))
            except Exception:
                engine.last_error = "The last loop failed. Entries wait for the next successful loop."
            stop.wait(engine.config.loop_seconds)

    worker = threading.Thread(target=loop, name="trademate-stocks", daemon=True)
    worker.start()
    print(f"TradeMate stocks API at http://{host}:{port}  ({'paper' if engine.config.dry_run else 'live'})", flush=True)
    if engine.account_message:
        print(engine.account_message, flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nTradeMate stocks stopped.")
    finally:
        stop.set()
        httpd.server_close()
