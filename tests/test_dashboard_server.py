"""The local dashboard server stays on loopback and does not serve files outside dist."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from trademate.dashboard_server import proxy_request, route_proxy, safe_static_path, serve


def test_static_path_stays_inside_dist(tmp_path):
    (tmp_path / "index.html").write_text("home", encoding="utf-8")
    nested = tmp_path / "assets"
    nested.mkdir()
    (nested / "app.js").write_text("js", encoding="utf-8")
    assert safe_static_path(tmp_path, "/").name == "index.html"
    assert safe_static_path(tmp_path, "/assets/app.js").name == "app.js"
    assert safe_static_path(tmp_path, "/risk").name == "index.html"
    assert safe_static_path(tmp_path, "/../etc/passwd") is None
    assert safe_static_path(tmp_path, "/assets/%2e%2e/%2e%2e/etc/passwd") is None


def test_serve_refuses_a_public_bind(tmp_path):
    with pytest.raises(ValueError):
        serve(tmp_path, "http://127.0.0.1:9", host="0.0.0.0", port=9)


def test_proxy_forwards_the_bot_response():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"status": "pong"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        status, _headers, body = proxy_request(
            f"http://127.0.0.1:{port}", "GET", "/api/v1/ping", {}, None
        )
    finally:
        server.shutdown()
        thread.join(timeout=3)
    assert status == 200
    assert json.loads(body)["status"] == "pong"


def test_engine_auth_header_replaces_the_proxy_password():
    seen: dict[str, str | None] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen["authorization"] = self.headers.get("Authorization")
            seen["custom"] = self.headers.get("X-TradeMate-Authorization")
            body = b"{}"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        status, _headers, _body = proxy_request(
            f"http://127.0.0.1:{port}",
            "GET",
            "/api/v1/ping",
            {
                "Authorization": "Basic caddy-password",
                "X-TradeMate-Authorization": "Bearer engine-token",
            },
            None,
        )
    finally:
        server.shutdown()
        thread.join(timeout=3)
    assert status == 200
    assert seen["authorization"] == "Bearer engine-token"
    assert seen["custom"] is None


def test_stocks_proxy_rewrites_to_the_stock_api():
    upstream, path = route_proxy(
        "/stocks-api/api/v1/show_config?dry=1",
        "http://127.0.0.1:8080",
        "http://127.0.0.1:8081",
    )
    assert upstream == "http://127.0.0.1:8081"
    assert path == "/api/v1/show_config?dry=1"
    crypto, crypto_path = route_proxy("/api/v1/ping", "http://127.0.0.1:8080", "http://127.0.0.1:8081")
    assert crypto == "http://127.0.0.1:8080"
    assert crypto_path == "/api/v1/ping"
    signals, signals_path = route_proxy(
        "/signals-api/api/v1/trademate/signals",
        "http://127.0.0.1:8080",
        "http://127.0.0.1:8081",
    )
    assert signals == "http://127.0.0.1:8083"
    assert signals_path == "/api/v1/trademate/signals"
