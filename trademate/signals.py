"""TradingView and Chartink signals. Every buy is sized by the Risk Engine.

The shared secret travels in the JSON body (``secret``). It is compared in
constant time and is never stored on the signal log. Paper is the default:
a live engine is refused unless ``live_allowed`` is set by the caller.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import tempfile
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .risk_engine import Decision, RiskEngine


def _same(left: str, right: str) -> bool:
    return hmac.compare_digest(
        hashlib.sha256(left.encode()).digest(),
        hashlib.sha256(right.encode()).digest(),
    )


@dataclass(frozen=True)
class SignalRequest:
    engine: str
    symbol: str
    pair: str
    side: str
    stop: float
    target: float
    product: str | None
    secret: str


class SignalService:
    def __init__(
        self,
        secret: str,
        *,
        executor=None,
        live_allowed: bool = False,
        dedupe_seconds: int = 120,
        rate_limit: int = 10,
        rate_window_seconds: int = 60,
        approval_above: dict[str, float] | None = None,
        approval_timeout_seconds: int = 300,
        path: Path | None = None,
    ) -> None:
        self.secret = secret or ""
        self.executor = executor
        self.live_allowed = live_allowed
        self.dedupe_seconds = dedupe_seconds
        self.rate_limit = rate_limit
        self.rate_window_seconds = rate_window_seconds
        self.approval_above = approval_above or {}
        self.approval_timeout_seconds = approval_timeout_seconds
        self.path = path
        self.log: list[dict] = []
        self._hits: list[tuple[datetime, str]] = []
        self._seen: dict[str, datetime] = {}
        self._seq = 1
        if path is not None and path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                loaded = []
            if isinstance(loaded, list):
                self.log = [row for row in loaded if isinstance(row, dict)]
                self._seq = len(self.log) + 1

    def submit(
        self,
        payload: dict,
        *,
        now: datetime,
        risk: RiskEngine | None = None,
        entry: float | None = None,
        positions: dict[str, float] | None = None,
        dry_run: bool = True,
    ) -> dict:
        self.expire(now)
        request, error = _parse(payload)
        if request is None:
            return self._record(now, _blank(), "rejected", error or "invalid signal", http=400, dry_run=dry_run)
        if not self.secret or not _same(request.secret, self.secret):
            return self._record(now, request, "rejected", "unauthorized", http=401, dry_run=dry_run)
        if not self._allow_rate(now, request.engine):
            return self._record(now, request, "rejected", "rate limit", http=429, dry_run=dry_run)
        duplicate = self._duplicate(now, request)
        if duplicate:
            return self._record(now, request, "rejected", "duplicate signal", http=409, dry_run=dry_run)
        if not dry_run and not self.live_allowed:
            return self._record(
                now,
                request,
                "rejected",
                "live webhook entries are off",
                http=403,
                dry_run=False,
            )
        if request.side == "sell":
            return self._sell(now, request, positions, dry_run)
        if risk is None or entry is None:
            if self.executor is None:
                return self._record(now, request, "rejected", "no price for symbol", http=409, dry_run=dry_run)
            return self._execute(now, request, None, dry_run, entry)
        decision = risk.evaluate_entry(request.pair, entry, request.stop, request.target, positions or {})
        if not decision.allowed:
            return self._record(
                now,
                request,
                "rejected",
                "; ".join(decision.reasons),
                http=409,
                dry_run=dry_run,
                reward_risk=decision.reward_risk,
            )
        threshold = self.approval_above.get(request.engine)
        if threshold is not None and decision.notional >= threshold:
            return self._record(
                now,
                request,
                "pending",
                f"approval required above {threshold:g}; send /approve",
                http=202,
                dry_run=dry_run,
                notional=decision.notional,
                quantity=decision.quantity,
                expires_at=now + timedelta(seconds=self.approval_timeout_seconds),
                entry=entry,
            )
        return self._execute(now, request, decision, dry_run, entry)

    def approve(
        self,
        approval_id: str,
        now: datetime,
        *,
        risk: RiskEngine | None = None,
        entry: float | None = None,
        positions: dict[str, float] | None = None,
        dry_run: bool = True,
    ) -> dict | None:
        self.expire(now)
        record = next((row for row in self.log if row.get("id") == approval_id), None)
        if record is None:
            return None
        if record.get("status") != "pending":
            return record
        request = SignalRequest(
            engine=record["engine"],
            symbol=record["symbol"],
            pair=record.get("pair") or record["symbol"],
            side=record["side"],
            stop=float(record["stop"]),
            target=float(record["target"]),
            product=record.get("product"),
            secret="",
        )
        price = entry if entry is not None else record.get("entry")
        if request.side == "buy" and risk is not None and price is not None:
            decision = risk.evaluate_entry(request.pair, float(price), request.stop, request.target, positions or {})
            if not decision.allowed:
                record["status"] = "rejected"
                record["reason"] = "; ".join(decision.reasons)
                record["http"] = 409
                self._persist()
                return record
        else:
            decision = None
        placed = self._place(request, decision, price)
        if placed:
            record["status"] = "rejected"
            record["reason"] = placed
            record["http"] = 409
        else:
            record["status"] = "accepted"
            record["reason"] = "approved"
            record["http"] = 200
        self._persist()
        return record

    def expire(self, now: datetime) -> list[dict]:
        cancelled: list[dict] = []
        for record in self.log:
            expires = record.get("expires_at")
            if record.get("status") != "pending" or not expires:
                continue
            moment = expires if isinstance(expires, datetime) else datetime.fromisoformat(str(expires))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=now.tzinfo)
            if now >= moment:
                record["status"] = "cancelled"
                record["reason"] = "approval timed out"
                record["http"] = 408
                cancelled.append(record)
        if cancelled:
            self._persist()
        return cancelled

    def _sell(self, now: datetime, request: SignalRequest, positions: dict[str, float] | None, dry_run: bool) -> dict:
        if positions is not None and request.pair not in positions and request.symbol not in positions:
            return self._record(now, request, "rejected", "no open position to sell", http=409, dry_run=dry_run)
        return self._execute(now, request, None, dry_run, None)

    def _execute(
        self,
        now: datetime,
        request: SignalRequest,
        decision: Decision | None,
        dry_run: bool,
        entry: float | None,
    ) -> dict:
        reason = self._place(request, decision, entry)
        if reason:
            return self._record(now, request, "rejected", reason, http=409, dry_run=dry_run)
        return self._record(
            now,
            request,
            "accepted",
            "ok",
            http=200,
            dry_run=dry_run,
            notional=decision.notional if decision else None,
            quantity=decision.quantity if decision else None,
            entry=entry,
        )

    def _place(self, request: SignalRequest, decision: Decision | None, entry: float | None) -> str | None:
        if self.executor is None:
            return None
        try:
            return self.executor(request, decision, entry)
        except Exception as exc:
            return str(exc) or "execution failed"

    def _allow_rate(self, now: datetime, engine: str) -> bool:
        window = now - timedelta(seconds=self.rate_window_seconds)
        self._hits = [item for item in self._hits if item[0] >= window]
        count = sum(1 for _moment, name in self._hits if name == engine)
        if count >= self.rate_limit:
            return False
        self._hits.append((now, engine))
        return True

    def _duplicate(self, now: datetime, request: SignalRequest) -> bool:
        key = f"{request.engine}|{request.symbol}|{request.side}|{request.stop}|{request.target}"
        previous = self._seen.get(key)
        self._seen[key] = now
        if previous is None:
            return False
        return (now - previous).total_seconds() < self.dedupe_seconds

    def _record(
        self,
        now: datetime,
        request: SignalRequest,
        status: str,
        reason: str,
        *,
        http: int,
        dry_run: bool,
        notional: float | None = None,
        quantity: float | None = None,
        reward_risk: float | None = None,
        expires_at: datetime | None = None,
        entry: float | None = None,
    ) -> dict:
        record = {
            "id": f"s{self._seq}",
            "time": now.isoformat(),
            "engine": request.engine,
            "symbol": request.symbol,
            "pair": request.pair,
            "side": request.side,
            "stop": request.stop,
            "target": request.target,
            "product": request.product,
            "status": status,
            "reason": reason,
            "http": http,
            "dry_run": dry_run,
            "notional": notional,
            "quantity": quantity,
            "reward_risk": reward_risk,
            "entry": entry,
            "expires_at": expires_at.isoformat() if isinstance(expires_at, datetime) else expires_at,
        }
        self._seq += 1
        self.log.append(record)
        self._persist()
        return record

    def _persist(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        public = [{key: value for key, value in row.items() if key != "secret"} for row in self.log[-200:]]
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(public, handle)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def _blank() -> SignalRequest:
    return SignalRequest("", "", "", "", 0.0, 0.0, None, "")


def _parse(payload: object) -> tuple[SignalRequest | None, str | None]:
    if not isinstance(payload, dict):
        return None, "expected a JSON object"
    engine = str(payload.get("engine") or "").lower()
    if engine not in {"crypto", "stocks"}:
        return None, "engine must be crypto or stocks"
    raw_symbol = str(payload.get("symbol") or payload.get("pair") or "").strip().upper()
    if not raw_symbol:
        return None, "symbol is required"
    side = str(payload.get("side") or "").lower()
    if side in {"long", "buy"}:
        side = "buy"
    elif side in {"short"}:
        return None, "short signals are rejected; both engines are long-only"
    elif side == "sell":
        side = "sell"
    else:
        return None, "side must be buy or sell"
    try:
        stop = float(payload.get("sl") if payload.get("sl") is not None else payload.get("stop"))
        target = float(payload.get("tp") if payload.get("tp") is not None else payload.get("target"))
    except (TypeError, ValueError):
        return None, "sl and tp are required numbers"
    product = payload.get("product")
    if product is not None and str(product).strip():
        product = str(product).upper()
        if product not in {"MIS", "CNC"}:
            return None, "product must be MIS or CNC"
    else:
        product = None
    if engine == "stocks":
        symbol = raw_symbol.split("/")[0]
        pair = f"{symbol}/INR"
    else:
        if "/" not in raw_symbol:
            return None, "crypto symbol must be a pair such as BTC/USDT"
        symbol = raw_symbol
        pair = raw_symbol
    secret = str(payload.get("secret") or "")
    return SignalRequest(engine, symbol, pair, side, stop, target, product, secret), None
