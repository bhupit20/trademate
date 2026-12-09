"""Check whether an exchange API key is allowed to withdraw.

Only Binance and Binance US expose a reliable restrictions endpoint. Other
exchanges return ``unknown`` so the caller can warn instead of pretending the
key was verified. The checker is injectable so tests never touch the network.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable

Opener = Callable[..., object]

BINANCE_HOSTS = {
    "binance": "https://api.binance.com",
    "binanceus": "https://api.binance.us",
}


@dataclass(frozen=True)
class WithdrawalCheck:
    """``disabled`` is the only status that means the key cannot withdraw.

    ``enabled`` means withdrawals are on. ``rejected`` means the exchange
    refused the key. ``unknown`` means the check could not be performed.
    """

    status: str
    detail: str = ""


def check_withdrawal_permission(
    exchange: str,
    key: str,
    secret: str,
    *,
    opener: Opener | None = None,
    timeout: float = 10,
) -> WithdrawalCheck:
    name = (exchange or "").strip().lower()
    host = BINANCE_HOSTS.get(name)
    if host is None:
        return WithdrawalCheck(
            "unknown",
            f"{exchange or 'this exchange'} does not expose a withdrawal-permission check",
        )
    return _check_binance(key, secret, host=host, opener=opener or urllib.request.urlopen, timeout=timeout)


def _check_binance(key: str, secret: str, *, host: str, opener: Opener, timeout: float) -> WithdrawalCheck:
    timestamp = int(time.time() * 1000)
    query = f"timestamp={timestamp}&recvWindow=5000"
    signature = hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()
    url = f"{host}/sapi/v1/account/apiRestrictions?{query}&signature={signature}"
    request = urllib.request.Request(url, headers={"X-MBX-APIKEY": key})
    try:
        with opener(request, timeout=timeout) as response:  # type: ignore[union-attr]
            payload = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return WithdrawalCheck("rejected", "The exchange rejected the API key.")
        return WithdrawalCheck("unknown", f"Withdrawal check returned HTTP {exc.code}.")
    except Exception:
        return WithdrawalCheck("unknown", "The exchange could not be reached to check withdrawal permission.")
    if not isinstance(payload, dict) or "enableWithdrawals" not in payload:
        return WithdrawalCheck("unknown", "The exchange did not say whether withdrawals are enabled.")
    if payload.get("enableWithdrawals"):
        return WithdrawalCheck("enabled", "The API key is allowed to withdraw.")
    return WithdrawalCheck("disabled", "Withdrawal permission is off.")
