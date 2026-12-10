"""One Telegram notifier for both engines.

The token is read from ``TELEGRAM_BOT_TOKEN`` and ``TELEGRAM_CHAT_ID``, or from
gitignored ``config/telegram.json``. A freqtrade ``telegram`` block is a last
resort for the same two fields. Nothing in this module writes the token to a
log line, a repr, or an error string.

Commands answer only in the configured chat. If no token is configured, send
is a no-op and the engines trade as before.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Mapping

logger = logging.getLogger("trademate.telegram")

IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_PATH = Path("config/telegram.json")
APPROVAL_PATH = Path("user_data/trademate/approvals.json")
CONFIRM_SECONDS = 60


def redact(text: str, secret: str) -> str:
    if not secret or secret not in text:
        return text
    return text.replace(secret, "[redacted]")


@dataclass(frozen=True)
class TelegramSettings:
    token: str = field(repr=False, default="")
    chat_id: str = ""
    approval_crypto: float | None = None
    approval_stocks: float | None = None
    approval_timeout_seconds: int = 300

    def threshold(self, engine: str) -> float | None:
        if engine == "crypto":
            return self.approval_crypto
        if engine == "stocks":
            return self.approval_stocks
        return None


def _positive(value: object) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return number


def _from_mapping(raw: Mapping) -> dict:
    approval = raw.get("approval_above") if isinstance(raw.get("approval_above"), dict) else {}
    timeout = raw.get("approval_timeout_seconds", 300)
    try:
        timeout_seconds = int(timeout)
    except (TypeError, ValueError):
        timeout_seconds = 300
    return {
        "token": str(raw.get("bot_token") or raw.get("token") or ""),
        "chat_id": str(raw.get("chat_id") or ""),
        "approval_crypto": _positive(approval.get("crypto", raw.get("approval_crypto"))),
        "approval_stocks": _positive(approval.get("stocks", raw.get("approval_stocks"))),
        "approval_timeout_seconds": timeout_seconds if timeout_seconds > 0 else 300,
    }


def load_settings(
    environ: Mapping[str, str] | None = None,
    path: Path | None = DEFAULT_PATH,
    freqtrade_config: Mapping | None = None,
) -> TelegramSettings | None:
    """Return settings, or None when no token and no approval threshold exist."""
    env = environ if environ is not None else os.environ
    found: dict = {
        "token": "",
        "chat_id": "",
        "approval_crypto": None,
        "approval_stocks": None,
        "approval_timeout_seconds": 300,
    }
    if freqtrade_config and isinstance(freqtrade_config.get("telegram"), dict):
        block = freqtrade_config["telegram"]
        if block.get("token") and block.get("chat_id"):
            found["token"] = str(block.get("token"))
            found["chat_id"] = str(block.get("chat_id"))
    file_path = path
    if file_path is not None and file_path.is_file():
        try:
            payload = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = None
        if isinstance(payload, dict):
            loaded = _from_mapping(payload)
            for key, value in loaded.items():
                if value not in ("", None):
                    found[key] = value
    if env.get("TELEGRAM_BOT_TOKEN"):
        found["token"] = env["TELEGRAM_BOT_TOKEN"]
    if env.get("TELEGRAM_CHAT_ID"):
        found["chat_id"] = env["TELEGRAM_CHAT_ID"]
    if env.get("TELEGRAM_APPROVAL_CRYPTO"):
        found["approval_crypto"] = _positive(env["TELEGRAM_APPROVAL_CRYPTO"])
    if env.get("TELEGRAM_APPROVAL_STOCKS"):
        found["approval_stocks"] = _positive(env["TELEGRAM_APPROVAL_STOCKS"])
    if env.get("TELEGRAM_APPROVAL_TIMEOUT"):
        try:
            found["approval_timeout_seconds"] = max(1, int(env["TELEGRAM_APPROVAL_TIMEOUT"]))
        except ValueError:
            pass
    if not found["token"] and found["approval_crypto"] is None and found["approval_stocks"] is None:
        return None
    return TelegramSettings(
        token=str(found["token"]),
        chat_id=str(found["chat_id"]),
        approval_crypto=found["approval_crypto"],
        approval_stocks=found["approval_stocks"],
        approval_timeout_seconds=int(found["approval_timeout_seconds"]),
    )


class Notifier:
    """Sends one plain-text message. Disabled notifiers return False."""

    def __init__(
        self,
        settings: TelegramSettings | None,
        opener: Callable[..., object] | None = None,
    ) -> None:
        self.settings = settings
        self.opener = opener or urllib.request.urlopen

    @property
    def enabled(self) -> bool:
        return bool(self.settings and self.settings.token and self.settings.chat_id)

    def send(self, text: str) -> bool:
        if not self.enabled or not text or self.settings is None:
            return False
        token = self.settings.token
        payload = json.dumps({"chat_id": self.settings.chat_id, "text": text}).encode()
        request = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self.opener(request, timeout=15) as response:
                response.read()
        except Exception as exc:
            logger.warning("Telegram send failed: %s", redact(str(exc), token))
            return False
        return True


def make_notifier(
    environ: Mapping[str, str] | None = None,
    freqtrade_config: Mapping | None = None,
) -> Notifier:
    return Notifier(load_settings(environ, freqtrade_config=freqtrade_config))


def format_entry(engine: str, symbol: str, quantity, price, stop, target, dry_run: bool) -> str:
    return "\n".join(
        [
            f"TradeMate {engine} ENTRY",
            f"{symbol} buy {quantity} @ {_num(price)}",
            f"stop {_num(stop)}  target {_num(target)}",
            "PAPER" if dry_run else "LIVE",
        ]
    )


def format_close(engine: str, kind: str, symbol: str, report: dict | None, dry_run: bool) -> str:
    title = "STOP" if kind == "stop" else "EXIT"
    lines = [f"TradeMate {engine} {title}", str(symbol)]
    if report:
        from .pnl import format_pnl_lines

        lines.append(format_pnl_lines(report))
    lines.append("PAPER" if dry_run else "LIVE")
    return "\n".join(lines)


def format_halt(engine: str, reason: str, dry_run: bool) -> str:
    return "\n".join(
        [
            f"TradeMate {engine} HALT",
            reason or "risk halt",
            "PAPER" if dry_run else "LIVE",
        ]
    )


def format_error(engine: str, message: str) -> str:
    return f"TradeMate {engine} ERROR\n{message}"


def format_signal(result: Mapping) -> str:
    return "\n".join(
        [
            f"TradeMate SIGNAL {str(result.get('status') or '').upper()}",
            f"{result.get('engine')} {result.get('symbol')} {result.get('side')}",
            str(result.get("reason") or ""),
        ]
    )


def format_digest(title: str, reports: list[dict]) -> str:
    from .pnl import format_pnl_lines

    lines = [f"TradeMate {title}"]
    if not reports:
        lines.append("No P&L available.")
    for report in reports:
        name = report.get("engine") or report.get("currency") or "book"
        lines.append(str(name))
        lines.append(format_pnl_lines(report))
    return "\n".join(lines)


def _num(value: object) -> str:
    try:
        return f"{float(value):.4g}"
    except (TypeError, ValueError):
        return "—"


def digest_due(now: datetime, sent: set[str]) -> list[str]:
    """Daily keys once the IST clock has passed 15:35 (stocks) or 23:55 (crypto).

    The weekly summary is Sunday at 23:55 IST, after the crypto daily note.
    """
    local = now.astimezone(IST)
    clock = (local.hour, local.minute)
    due: list[str] = []
    if clock >= (15, 35):
        due.append(f"stocks-daily-{local.date().isoformat()}")
    if clock >= (23, 55):
        due.append(f"crypto-daily-{local.date().isoformat()}")
        if local.weekday() == 6:
            year, week, _ = local.isocalendar()
            due.append(f"weekly-{year}-W{week:02d}")
    return [key for key in due if key not in sent]


@dataclass
class Reply:
    text: str
    action: str
    engine: str | None = None
    approval_id: str | None = None


class CommandSession:
    """Parse commands. A chat other than ``chat_id`` gets silence, not a reply."""

    def __init__(self, chat_id: str, confirm_seconds: int = CONFIRM_SECONDS) -> None:
        self.chat_id = str(chat_id)
        self.confirm_seconds = confirm_seconds
        self.confirm_until: datetime | None = None

    def handle(self, chat_id: object, text: str, now: datetime) -> Reply | None:
        if str(chat_id) != self.chat_id:
            return None
        command, arg = _split_command(text or "")
        if command == "/killswitch":
            return self._kill(arg, now)
        if command == "/pause":
            return Reply(f"Pausing {arg or 'both engines'}.", "pause", engine=arg or "all")
        if command == "/resume":
            return Reply(f"Resuming {arg or 'both engines'}.", "resume", engine=arg or "all")
        if command == "/approve":
            if not arg:
                return Reply("Send /approve and the id.", "noop")
            return Reply(f"Approving {arg}.", "approve", approval_id=arg)
        if command == "/status":
            return Reply("Status.", "status")
        if command == "/pnl":
            return Reply("P&L.", "pnl")
        if command == "/positions":
            return Reply("Positions.", "positions")
        if command in {"/start", "/help"}:
            return Reply(_help_text(), "help")
        if command.startswith("/"):
            return Reply(_help_text(), "help")
        return None

    def _kill(self, arg: str, now: datetime) -> Reply:
        if arg == "confirm":
            if self.confirm_until is not None and now <= self.confirm_until:
                self.confirm_until = None
                return Reply(
                    "Flattening every paper or live position and stopping both engines.",
                    "kill",
                )
            return Reply("Kill switch is not armed. Send /killswitch first.", "noop")
        self.confirm_until = now + timedelta(seconds=self.confirm_seconds)
        return Reply(
            "Reply /killswitch confirm within "
            f"{self.confirm_seconds}s to flatten every paper or live position and stop both engines.",
            "arm",
        )


def _split_command(text: str) -> tuple[str, str]:
    parts = text.strip().split()
    if not parts:
        return "", ""
    head = parts[0].split("@", 1)[0].lower()
    return head, " ".join(parts[1:]).strip().lower()


def _help_text() -> str:
    return "\n".join(
        [
            "TradeMate commands",
            "/status  /pnl  /positions",
            "/pause [crypto|stocks]  /resume [crypto|stocks]",
            "/killswitch  then  /killswitch confirm",
            "/approve <id>",
        ]
    )


@dataclass
class PendingTrade:
    id: str
    engine: str
    symbol: str
    notional: float
    stop: float
    target: float
    product: str | None
    created_at: datetime
    expires_at: datetime
    status: str = "pending"


class ApprovalQueue:
    """Holds a trade until ``/approve`` or the timeout."""

    def __init__(self, timeout_seconds: int = 300) -> None:
        self.timeout_seconds = timeout_seconds
        self.items: dict[str, PendingTrade] = {}
        self._seq = 1

    def hold(
        self,
        *,
        engine: str,
        symbol: str,
        notional: float,
        stop: float,
        target: float,
        product: str | None,
        now: datetime,
    ) -> PendingTrade:
        item = PendingTrade(
            id=f"a{self._seq}",
            engine=engine,
            symbol=symbol,
            notional=notional,
            stop=stop,
            target=target,
            product=product,
            created_at=now,
            expires_at=now + timedelta(seconds=self.timeout_seconds),
        )
        self._seq += 1
        self.items[item.id] = item
        return item

    def pending_for(self, engine: str, symbol: str) -> PendingTrade | None:
        for item in self.items.values():
            if item.engine == engine and item.symbol == symbol and item.status in {"pending", "approved"}:
                return item
        return None

    def approve(self, approval_id: str, now: datetime) -> PendingTrade | None:
        self.expire_due(now)
        item = self.items.get(approval_id)
        if item is None or item.status != "pending":
            return None
        item.status = "approved"
        return item

    def consume(self, approval_id: str) -> None:
        item = self.items.get(approval_id)
        if item is not None and item.status == "approved":
            item.status = "consumed"

    def expire_due(self, now: datetime) -> list[PendingTrade]:
        cancelled: list[PendingTrade] = []
        for item in self.items.values():
            if item.status == "pending" and now >= item.expires_at:
                item.status = "expired"
                cancelled.append(item)
        return cancelled


class ApprovalStore:
    """File-backed queue shared by the engines and the command process."""

    def __init__(self, path: Path, timeout_seconds: int) -> None:
        self.path = path
        self.timeout_seconds = timeout_seconds

    def load(self) -> ApprovalQueue:
        queue = ApprovalQueue(self.timeout_seconds)
        if not self.path.is_file():
            return queue
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return queue
        if not isinstance(payload, dict):
            return queue
        queue._seq = int(payload.get("seq") or 1)
        for row in payload.get("items") or []:
            if not isinstance(row, dict):
                continue
            try:
                item = PendingTrade(
                    id=str(row["id"]),
                    engine=str(row["engine"]),
                    symbol=str(row["symbol"]),
                    notional=float(row["notional"]),
                    stop=float(row["stop"]),
                    target=float(row["target"]),
                    product=row.get("product"),
                    created_at=_parse_time(row["created_at"]),
                    expires_at=_parse_time(row["expires_at"]),
                    status=str(row.get("status") or "pending"),
                )
            except (KeyError, TypeError, ValueError):
                continue
            queue.items[item.id] = item
        return queue

    def save(self, queue: ApprovalQueue) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "seq": queue._seq,
            "items": [
                {
                    "id": item.id,
                    "engine": item.engine,
                    "symbol": item.symbol,
                    "notional": item.notional,
                    "stop": item.stop,
                    "target": item.target,
                    "product": item.product,
                    "created_at": item.created_at.isoformat(),
                    "expires_at": item.expires_at.isoformat(),
                    "status": item.status,
                }
                for item in queue.items.values()
            ],
        }
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def gate(
        self,
        engine: str,
        symbol: str,
        notional: float,
        stop: float,
        target: float,
        product: str | None,
        now: datetime,
    ) -> tuple[str, PendingTrade | None]:
        queue = self.load()
        expired = queue.expire_due(now)
        matched = [item for item in expired if item.engine == engine and item.symbol == symbol]
        if matched:
            self.save(queue)
            return "cancel", matched[-1]
        active = queue.pending_for(engine, symbol)
        if active is not None and active.status == "approved":
            queue.consume(active.id)
            self.save(queue)
            return "pass", active
        if active is not None and active.status == "pending":
            self.save(queue)
            return "hold", active
        item = queue.hold(
            engine=engine,
            symbol=symbol,
            notional=notional,
            stop=stop,
            target=target,
            product=product,
            now=now,
        )
        self.save(queue)
        return "hold", item

    def approve(self, approval_id: str, now: datetime) -> PendingTrade | None:
        queue = self.load()
        item = queue.approve(approval_id, now)
        self.save(queue)
        return item


def entry_gate(
    engine: str,
    symbol: str,
    notional: float,
    stop: float,
    target: float,
    product: str | None,
    now: datetime,
    *,
    settings: TelegramSettings | None = None,
    store: ApprovalStore | None = None,
    environ: Mapping[str, str] | None = None,
) -> str:
    """``pass`` when the trade is under the threshold or already approved.

    ``hold`` parks it. ``cancel`` means the previous hold timed out.
    No threshold, or no settings, returns ``pass`` and does not touch disk.
    """
    chosen = settings if settings is not None else load_settings(environ)
    if chosen is None:
        return "pass"
    threshold = chosen.threshold(engine)
    if threshold is None or notional < threshold:
        return "pass"
    book = store or ApprovalStore(APPROVAL_PATH, chosen.approval_timeout_seconds)
    try:
        verdict, item = book.gate(engine, symbol, notional, stop, target, product, now)
    except OSError:
        logger.warning("Approval book could not be saved")
        return "cancel"
    if verdict == "hold" and item is not None:
        return f"hold:{item.id}"
    return verdict


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed
