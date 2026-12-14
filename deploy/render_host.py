#!/usr/bin/env python3
"""Write the localhost Caddy site and the crypto API file from the env file.

The env file stays the source of the passwords. This script never prints them.
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Mapping

REQUIRED = (
    "TRADEMATE_BASIC_PASSWORD",
    "TRADEMATE_API_PASSWORD",
    "TRADEMATE_STOCKS_API_PASSWORD",
    "TRADEMATE_STOCKS_JWT_SECRET",
    "TRADEMATE_WEBHOOK_SECRET",
)

_IP = re.compile(r"^[0-9A-Fa-f:.]+(?:/\d{1,3})?$")


def shell_exports(env: Mapping[str, str], keys: tuple[str, ...]) -> str:
    """Shell assignments for a few keys. Values are quoted so passwords stay intact."""
    return "".join(f"export {key}={shlex.quote(env.get(key, ''))}\n" for key in keys)


def load_env_file(path: Path) -> dict[str, str]:
    data: dict[str, str] = {}
    if not path.is_file():
        return data
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        data[key.strip()] = value.strip().strip('"').strip("'")
    return data


def is_placeholder(value: str) -> bool:
    text = value.strip()
    if not text:
        return True
    lowered = text.lower()
    return "replace-me" in lowered or lowered in {"your_key", "your_secret", "changeme", "password"}


def readiness_errors(env: Mapping[str, str]) -> list[str]:
    errors: list[str] = []
    if env.get("TRADEMATE_WEBHOOK_LIVE") == "yes":
        errors.append("Remove TRADEMATE_WEBHOOK_LIVE. This host stays on paper.")
    for key in REQUIRED:
        if is_placeholder(env.get(key, "")):
            errors.append(f"Set {key} in /etc/trademate/trademate.env.")
    if env.get("TRADEMATE_DOMAIN"):
        email = env.get("TRADEMATE_ACME_EMAIL", "")
        if "@" not in email or email.endswith("@example.com") or is_placeholder(email):
            errors.append("Set TRADEMATE_ACME_EMAIL to a real address when TRADEMATE_DOMAIN is set.")
    allow = env.get("TRADEMATE_ALLOW_IPS", "").strip()
    if allow:
        try:
            parse_allow_ips(allow)
        except ValueError as exc:
            errors.append(str(exc))
    return errors


def secrets_ready(env: Mapping[str, str]) -> bool:
    return not readiness_errors(env)


def parse_allow_ips(raw: str) -> list[str]:
    parts = [part for part in raw.split() if part]
    for part in parts:
        if not _IP.fullmatch(part):
            raise ValueError(f"TRADEMATE_ALLOW_IPS has a bad entry: {part}")
    return parts


def render_caddy(
    *,
    site: str,
    user: str,
    acme_email: str = "",
    allow_ips: list[str] | None = None,
) -> str:
    address = "https://" if not site else f"https://{site}"
    internal = address == "https://"
    email = f"\temail {acme_email}\n" if acme_email and not internal else ""
    # disable_redirects keeps port 80 closed. The public listener is 443.
    # The bcrypt hash is {$TRADEMATE_BASIC_HASH}. Caddy 2.6 reads that from
    # the environment; a literal $ in the file is parsed as an env name.
    if internal:
        tls = "\ttls internal\n"
    else:
        tls = "\ttls {\n\t\tissuer acme {\n\t\t\tdisable_http_challenge\n\t\t}\n\t}\n"
    allow = ""
    if allow_ips:
        allow = (
            "\t@allowed remote_ip "
            + " ".join(allow_ips)
            + "\n\thandle @allowed {\n"
            + _handlers(user, indent="\t\t")
            + "\t}\n\thandle {\n\t\trespond \"Forbidden\" 403\n\t}\n"
        )
        body = allow
    else:
        body = _handlers(user, indent="\t")
    return (
        "{\n"
        "\tadmin off\n"
        "\tauto_https disable_redirects\n"
        f"{email}"
        "}\n\n"
        f"{address} {{\n"
        f"{tls}"
        "\tencode gzip\n"
        "\tlog {\n"
        "\t\toutput file /var/log/caddy/access.log\n"
        "\t}\n"
        f"{body}"
        "}\n"
    )


def _handlers(user: str, *, indent: str) -> str:
    step = indent
    inner = indent + "\t"
    # The dashboard sends engine credentials in X-TradeMate-Authorization so
    # Caddy can keep using Authorization for this password. The webhook is
    # the exception: TradingView posts the shared secret in the JSON body.
    return (
        f"{step}@webhook path /signals-api/webhook/signal /signals-api/webhook/signal/*\n"
        f"{step}handle @webhook {{\n"
        f"{inner}reverse_proxy 127.0.0.1:8088\n"
        f"{step}}}\n"
        f"{step}handle {{\n"
        f"{inner}basicauth {{\n"
        f"{inner}\t{user} {{$TRADEMATE_BASIC_HASH}}\n"
        f"{inner}}}\n"
        f"{inner}reverse_proxy 127.0.0.1:8088\n"
        f"{step}}}\n"
    )


def closed_caddy() -> str:
    """A valid file that does not listen, used until the passwords are real."""
    return "{\n\tadmin off\n}\n"


def hash_password(password: str) -> str:
    result = subprocess.run(
        ["caddy", "hash-password", "--plaintext", password],
        check=True,
        capture_output=True,
        text=True,
    )
    digest = result.stdout.strip()
    if not digest.startswith("$2"):
        raise RuntimeError("caddy hash-password did not return a bcrypt hash.")
    return digest


def ensure_crypto_config(path: Path, env: Mapping[str, str]) -> bool:
    """Write config.local.json from the env file. Return True when it changed.

    An existing file keeps its jwt until the env file has a real
    TRADEMATE_API_JWT_SECRET. The listen address stays on loopback, and
    dry_run stays true.
    """
    username = env.get("TRADEMATE_API_USERNAME") or "trademate"
    password = env.get("TRADEMATE_API_PASSWORD") or ""
    jwt = env.get("TRADEMATE_API_JWT_SECRET") or ""
    existing: dict = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            loaded = {}
        if isinstance(loaded, dict):
            existing = loaded
    api = existing.get("api_server") if isinstance(existing.get("api_server"), dict) else {}
    if is_placeholder(password):
        password = str(api.get("password") or "")
    if is_placeholder(jwt):
        jwt = str(api.get("jwt_secret_key") or "")
    if is_placeholder(username):
        username = str(api.get("username") or "trademate")
    if is_placeholder(password):
        return False
    if is_placeholder(jwt):
        jwt = secrets.token_urlsafe(32)
    document = dict(existing)
    document.pop("exchange", None)
    document["dry_run"] = True
    api_out = dict(api)
    api_out.update(
        {
            "enabled": True,
            "listen_ip_address": "127.0.0.1",
            "listen_port": 8080,
            "verbosity": api_out.get("verbosity") or "error",
            "enable_openapi": False,
            "jwt_secret_key": jwt,
            "username": username,
            "password": password,
        }
    )
    if "CORS_origins" not in api_out:
        api_out["CORS_origins"] = []
    document["api_server"] = api_out
    text = json.dumps(document, indent=2) + "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return True


def write_text(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render the TradeMate Caddy site and crypto API file")
    parser.add_argument("--env", default="/etc/trademate/trademate.env")
    parser.add_argument("--root", default="/opt/trademate")
    parser.add_argument("--caddy-out", default="/etc/caddy/Caddyfile")
    parser.add_argument("--hash-env", default="/etc/caddy/basicauth.env")
    args = parser.parse_args(argv)
    env_path = Path(args.env)
    root = Path(args.root)
    env = load_env_file(env_path)
    errors = readiness_errors(env)
    config_path = root / "config" / "config.local.json"
    if ensure_crypto_config(config_path, env):
        print(f"Wrote {config_path} (mode 600).")
    caddy_path = Path(args.caddy_out)
    if errors:
        write_text(caddy_path, closed_caddy())
        print("Caddy is not serving yet. Finish /etc/trademate/trademate.env and run this again.")
        for error in errors:
            print(f"- {error}")
        return 0
    try:
        digest = hash_password(env["TRADEMATE_BASIC_PASSWORD"])
    except (OSError, subprocess.CalledProcessError, RuntimeError) as exc:
        print(f"Could not hash the dashboard password: {exc}", file=sys.stderr)
        return 1
    allow: list[str] = []
    if env.get("TRADEMATE_ALLOW_IPS", "").strip():
        allow = parse_allow_ips(env["TRADEMATE_ALLOW_IPS"])
    text = render_caddy(
        site=env.get("TRADEMATE_DOMAIN", "").strip(),
        user=env.get("TRADEMATE_BASIC_USER") or "trademate",
        acme_email=env.get("TRADEMATE_ACME_EMAIL", "").strip(),
        allow_ips=allow,
    )
    write_text(caddy_path, text)
    write_text(Path(args.hash_env), f"TRADEMATE_BASIC_HASH={digest}\n", mode=0o600)
    print(f"Wrote {caddy_path}.")
    print(f"Wrote {args.hash_env} (mode 600). Caddy reads TRADEMATE_BASIC_HASH from it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
