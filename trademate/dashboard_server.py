"""Serve the built TradeMate dashboard and proxy /api to the local bot.

Binding is loopback only. The browser talks to this process, so the bot does
not need CORS for the served dashboard. Direct access from another origin
still needs ``api_server.CORS_origins``.
"""

from __future__ import annotations

import os
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

# Caddy basic auth uses Authorization. The browser sends engine credentials here
# so the proxy can replace Authorization before the request reaches the engine.
ENGINE_AUTH_HEADER = "x-trademate-authorization"

HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "host",
}

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".map": "application/json; charset=utf-8",
}


def safe_static_path(root: Path, url_path: str) -> Path | None:
    """Resolve a URL path inside ``root``, or the SPA index for client routes.

    Paths that escape ``root`` return None. Missing files fall back to
    ``index.html`` so the dashboard router can handle them.
    """
    root = root.resolve()
    raw = unquote(url_path.split("?", 1)[0].split("#", 1)[0])
    if raw in ("", "/"):
        raw = "/index.html"
    relative = raw.lstrip("/")
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    if candidate.is_file():
        return candidate
    index = root / "index.html"
    if index.is_file():
        return index
    return None


def route_proxy(
    path: str,
    crypto_upstream: str,
    stocks_upstream: str,
    signals_upstream: str = "http://127.0.0.1:8083",
) -> tuple[str, str]:
    """Send each browser prefix to the matching local process.

    ``/stocks-api`` and ``/signals-api`` are stripped. ``/api`` stays as it is
    for the crypto bot.
    """
    base, _, query = path.partition("?")
    for prefix, upstream in (("/stocks-api", stocks_upstream), ("/signals-api", signals_upstream)):
        if base == prefix or base.startswith(prefix + "/"):
            rewritten = base[len(prefix) :] or "/"
            if not rewritten.startswith("/"):
                rewritten = "/" + rewritten
            if query:
                rewritten = f"{rewritten}?{query}"
            return upstream, rewritten
    return crypto_upstream, path


def proxy_request(
    upstream: str,
    method: str,
    path: str,
    headers: dict[str, str],
    body: bytes | None,
) -> tuple[int, list[tuple[str, str]], bytes]:
    url = upstream.rstrip("/") + path
    forwarded = {
        key: value
        for key, value in headers.items()
        if key.lower() not in HOP_HEADERS and key.lower() != ENGINE_AUTH_HEADER
    }
    engine_auth = next(
        (value for key, value in headers.items() if key.lower() == ENGINE_AUTH_HEADER and value),
        "",
    )
    if engine_auth:
        forwarded["Authorization"] = engine_auth
    forwarded["Accept-Encoding"] = "identity"
    data = body if method not in {"GET", "HEAD"} else None
    request = urllib.request.Request(url, data=data, headers=forwarded, method=method)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = response.read()
            status = response.status
            header_items = list(response.headers.items())
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        status = exc.code
        header_items = list(exc.headers.items()) if exc.headers else []
    kept = [
        (key, value)
        for key, value in header_items
        if key.lower() not in HOP_HEADERS and key.lower() != "content-length"
    ]
    return status, kept, payload


def make_handler(
    dist: Path,
    upstream: str,
    stocks_upstream: str = "http://127.0.0.1:8081",
    signals_upstream: str = "http://127.0.0.1:8083",
):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args) -> None:
            sys.stderr.write("dashboard: " + (fmt % args) + "\n")

        def _serve_static(self) -> None:
            path = safe_static_path(dist, self.path)
            if path is None:
                self.send_error(404, "Dashboard build not found")
                return
            payload = path.read_bytes()
            content_type = CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            if path.name == "index.html":
                self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)

        def _serve_proxy(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(length) if length else None
            headers = {key: value for key, value in self.headers.items()}
            target, proxied = route_proxy(self.path, upstream, stocks_upstream, signals_upstream)
            try:
                status, response_headers, payload = proxy_request(
                    target, self.command, proxied, headers, body
                )
            except Exception as exc:
                message = f"Bot API is not reachable: {exc}".encode()
                self.send_response(502)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(message)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(message)
                return
            self.send_response(status)
            for key, value in response_headers:
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)

        def _dispatch(self) -> None:
            path = self.path.split("?", 1)[0]
            if (
                path == "/api"
                or path.startswith("/api/")
                or path == "/stocks-api"
                or path.startswith("/stocks-api/")
                or path == "/signals-api"
                or path.startswith("/signals-api/")
            ):
                self._serve_proxy()
            else:
                self._serve_static()

        do_GET = _dispatch
        do_POST = _dispatch
        do_DELETE = _dispatch
        do_PUT = _dispatch
        do_HEAD = _dispatch
        do_OPTIONS = _dispatch

    return Handler


def serve(
    dist: Path,
    upstream: str,
    host: str = "127.0.0.1",
    port: int = 8088,
    stocks_upstream: str = "http://127.0.0.1:8081",
    signals_upstream: str = "http://127.0.0.1:8083",
) -> None:
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("The dashboard server only binds to loopback.")
    httpd = ThreadingHTTPServer((host, port), make_handler(dist, upstream, stocks_upstream, signals_upstream))
    print(f"TradeMate dashboard at http://{host}:{port}  (bot API {upstream})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nTradeMate dashboard stopped.")
    finally:
        httpd.server_close()


def main() -> None:
    dist = Path(__file__).resolve().parents[1] / "dashboard" / "dist"
    if not (dist / "index.html").is_file():
        print("Build the dashboard first: ./scripts/serve-dashboard.sh", file=sys.stderr)
        raise SystemExit(1)
    host = "127.0.0.1"
    port = int(os.environ.get("TRADEMATE_DASHBOARD_PORT", "8088"))
    upstream = os.environ.get("TRADEMATE_API_UPSTREAM", "http://127.0.0.1:8080")
    stocks = os.environ.get("TRADEMATE_STOCKS_API_UPSTREAM", "http://127.0.0.1:8081")
    serve(dist, upstream, host, port, stocks)


if __name__ == "__main__":
    main()
