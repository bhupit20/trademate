"""Localhost OAuth helper for a normal daily Upstox token.

The browser opens the official authorize dialog. Upstox redirects to the
registered URI on this machine, and the code is exchanged at
``POST /v2/login/authorization/token``. The access token is written to the
gitignored login file with mode 600. The home token file is left alone.
"""

from __future__ import annotations

import secrets
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .calendar import IST
from .tokens import AccessToken, save_oauth_token
from .upstox import UpstoxClient, authorization_url


def capture_code(redirect_uri: str, state: str, timeout: float = 180) -> str:
    parsed = urlparse(redirect_uri)
    host = parsed.hostname or ""
    if host not in {"127.0.0.1", "localhost"}:
        raise ValueError("The Upstox redirect URI must be on localhost.")
    port = parsed.port
    if port is None:
        raise ValueError("The Upstox redirect URI needs a port, for example http://127.0.0.1:8082/callback.")
    path = parsed.path or "/"
    box: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            incoming = urlparse(self.path)
            if incoming.path != path:
                self.send_error(404)
                return
            query = parse_qs(incoming.query)
            if query.get("state", [""])[0] != state:
                self.send_error(400, "state did not match")
                return
            code = query.get("code", [""])[0]
            if not code:
                self.send_error(400, "missing code")
                return
            box["code"] = code
            body = b"TradeMate has the Upstox code. You can close this tab."
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args) -> None:
            return

    # One request at a time. A threaded server returns from handle_request
    # before the handler records the code, and the wait loop then gives up.
    server = HTTPServer((host if host != "localhost" else "127.0.0.1", port), Handler)
    server.timeout = timeout
    seen = {"request": False}
    original_get = Handler.do_GET

    def _marked_get(self) -> None:  # type: ignore[no-untyped-def]
        seen["request"] = True
        original_get(self)

    Handler.do_GET = _marked_get  # type: ignore[method-assign]
    try:
        while "code" not in box:
            seen["request"] = False
            server.handle_request()
            if not seen["request"]:
                break
    finally:
        server.server_close()
    code = box.get("code", "")
    if not code:
        raise TimeoutError("No Upstox redirect arrived. Check the redirect URI on the app and try again.")
    return code


def login(
    *,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    token_file: Path,
    opener=None,
    transport=None,
    timeout: float = 180,
) -> AccessToken:
    if not client_id or not client_secret:
        raise ValueError("Set UPSTOX_API_KEY and UPSTOX_API_SECRET. They are not stored in the repo.")
    state = secrets.token_urlsafe(12)
    url = authorization_url(client_id, redirect_uri, state)
    print("Open this Upstox login URL if the browser does not:")
    print(url)
    if opener is not None:
        try:
            opener(url)
        except Exception:
            pass
    code = capture_code(redirect_uri, state, timeout=timeout)
    client = UpstoxClient(transport=transport)
    payload = client.exchange_code(
        code=code,
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=redirect_uri,
    )
    access = str(payload.get("access_token") or "")
    if not access:
        raise RuntimeError("Upstox did not return an access token.")
    extended = bool(payload.get("isExtended") or payload.get("is_extended"))
    issued = datetime.now(IST)
    saved = save_oauth_token(
        token_file,
        access,
        issued_at=issued,
        is_extended=extended,
        user_id=str(payload.get("user_id") or ""),
    )
    print(f"Saved an Upstox token to {token_file} (mode 600).")
    if extended:
        print("Upstox marked this token as extended. Live orders may still require a daily token from your static IP.")
    else:
        print("This daily token expires at the next 03:30 IST. Log in again before the next session if you trade live.")
    return saved
