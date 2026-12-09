"""Where an Upstox access token is read from. Nothing here is committed.

Order, unless a file is passed explicitly:

1. ``UPSTOX_ACCESS_TOKEN``
2. A still-valid daily token written by ``trademate-cli stocks login``
3. ``~/.trademate/upstox_access_token`` (raw token, mode 600 on the owner's machine)
4. An expired daily file, so the caller can say it lapsed

A raw home file has no local expiry. Extended tokens (``isExtended``) stay
valid until their stored ``expires_at`` instead of the next 03:30 IST.
The daily OAuth helper writes ``config/upstox_token.json`` and does not
overwrite the home file.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .calendar import IST

HOME_RELATIVE = Path(".trademate") / "upstox_access_token"


@dataclass(frozen=True)
class AccessToken:
    access_token: str
    source: str
    is_extended: bool | None
    expires_at: datetime | None

    @property
    def label(self) -> str:
        if self.source == "env":
            return "UPSTOX_ACCESS_TOKEN"
        if self.source == "home":
            return "home token file"
        if self.is_extended:
            return "extended token"
        return "daily login"


def token_is_current(token: AccessToken, now: datetime) -> bool:
    if token.expires_at is None:
        return True
    moment = now.astimezone(IST) if now.tzinfo else now.replace(tzinfo=IST)
    expiry = token.expires_at.astimezone(IST) if token.expires_at.tzinfo else token.expires_at.replace(tzinfo=IST)
    return moment < expiry


def daily_expiry(issued_at: datetime) -> datetime:
    """Upstox daily tokens last until 03:30 IST the next session morning.

    A token minted at 20:00 Tuesday expires 03:30 Wednesday. A token minted
    at 02:30 Wednesday expires 03:30 the same morning.
    """
    local = issued_at.astimezone(IST) if issued_at.tzinfo else issued_at.replace(tzinfo=IST)
    expiry = local.replace(hour=3, minute=30, second=0, microsecond=0)
    if local >= expiry:
        expiry += timedelta(days=1)
    return expiry


def _parse_moment(value: str) -> datetime:
    text = value.replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=IST)


def load_token_file(path: Path, *, source: str) -> AccessToken | None:
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return None
    if text.startswith("{"):
        payload = json.loads(text)
        raw = str(payload.get("access_token") or payload.get("accessToken") or "").strip()
        if not raw:
            return None
        extended = payload.get("is_extended", payload.get("isExtended"))
        is_extended = bool(extended) if extended is not None else None
        expiry = payload.get("expires_at") or payload.get("expiresAt")
        expires_at = _parse_moment(str(expiry)) if expiry else None
        return AccessToken(raw, source, is_extended, expires_at)
    return AccessToken(text.split()[0], source, None, None)


def resolve_token(
    environ: dict[str, str] | None = None,
    *,
    home: Path | None = None,
    oauth_file: Path | None = None,
    explicit_file: Path | None = None,
    now: datetime | None = None,
) -> AccessToken | None:
    env = environ if environ is not None else dict(os.environ)
    moment = now or datetime.now(IST)
    if explicit_file is not None:
        return load_token_file(Path(explicit_file), source="file")
    raw_env = (env.get("UPSTOX_ACCESS_TOKEN") or "").strip()
    if raw_env:
        return AccessToken(raw_env, "env", None, None)
    oauth = load_token_file(Path(oauth_file), source="file") if oauth_file else None
    home_file = (home if home is not None else Path.home()) / HOME_RELATIVE
    home_token = load_token_file(home_file, source="home")
    if oauth is not None and token_is_current(oauth, moment):
        return oauth
    if home_token is not None:
        return home_token
    return oauth


def save_oauth_token(
    path: Path,
    access_token: str,
    *,
    issued_at: datetime,
    is_extended: bool = False,
    expires_at: datetime | None = None,
    user_id: str = "",
) -> AccessToken:
    """Write the daily login file with mode 600. Does not touch the home file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if is_extended:
        expiry = expires_at
    else:
        expiry = expires_at or daily_expiry(issued_at)
    payload = {
        "access_token": access_token,
        "issued_at": issued_at.astimezone(IST).isoformat(),
        "expires_at": expiry.astimezone(IST).isoformat() if expiry else None,
        "is_extended": is_extended,
        "user_id": user_id,
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return AccessToken(access_token, "file", is_extended, expiry)
