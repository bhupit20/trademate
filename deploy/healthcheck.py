#!/usr/bin/env python3
"""Ping the local engines and tell Telegram when one stops answering.

The alerts process already warns after a successful ping goes quiet. This
timer covers that process too, and the dashboard. A failure has to repeat
once before the first alert, so a slow boot does not page. A paper-only
violation alerts on the first check.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Mapping

from trademate.telegram import format_error, make_notifier

CONFIRM_FAILURES = 2
REMIND_AFTER = timedelta(hours=6)
STATE_PATH = Path("user_data/trademate/health-state.json")
PAPER_CONFIGS = (
    Path("config/config.dry-run.json"),
    Path("config/config.stocks.paper.json"),
    Path("config/config.local.json"),
)


@dataclass(frozen=True)
class Probe:
    name: str
    url: str
    accept: frozenset[int]


PROBES = (
    Probe("crypto", "http://127.0.0.1:8080/api/v1/ping", frozenset({200})),
    Probe("stocks", "http://127.0.0.1:8081/api/v1/ping", frozenset({200, 401})),
    Probe("alerts", "http://127.0.0.1:8083/api/v1/ping", frozenset({200})),
    Probe("dashboard", "http://127.0.0.1:8088/", frozenset({200})),
)


def probe_status(url: str, opener: Callable[..., object], timeout: float = 5) -> int | None:
    """Return the HTTP status, or None when nothing accepted the connection."""
    request = urllib.request.Request(url, method="GET")
    try:
        with opener(request, timeout=timeout) as response:
            response.read(512)
            return int(getattr(response, "status", 200))
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except Exception:
        return None


def transition(
    slot: Mapping | None,
    *,
    up: bool,
    now: datetime,
    down_text: str,
    still_text: str,
    up_text: str,
    confirm: int = CONFIRM_FAILURES,
    remind_after: timedelta = REMIND_AFTER,
) -> tuple[dict, str | None]:
    """Move one service's state forward and return the next Telegram text."""
    current = dict(slot or {})
    failures = int(current.get("failures") or 0)
    alerted = bool(current.get("alerted"))
    last_alert = current.get("last_alert")
    if up:
        message = up_text if alerted else None
        return {"failures": 0, "alerted": False, "last_alert": None}, message
    failures += 1
    updated = {"failures": failures, "alerted": alerted, "last_alert": last_alert}
    if failures >= confirm and not alerted:
        updated["alerted"] = True
        updated["last_alert"] = now.isoformat()
        return updated, down_text
    if alerted and isinstance(last_alert, str):
        try:
            sent = datetime.fromisoformat(last_alert)
        except ValueError:
            sent = now - remind_after
        if now - sent >= remind_after:
            updated["last_alert"] = now.isoformat()
            return updated, still_text
    return updated, None


def paper_problem(environ: Mapping[str, str], root: Path | None = None) -> str | None:
    """Return a sentence when this tree is no longer paper-only."""
    if environ.get("TRADEMATE_WEBHOOK_LIVE") == "yes":
        return "TRADEMATE_WEBHOOK_LIVE is set. This host stays on paper."
    base = root or Path.cwd()
    config_dir = base / "config"
    if (config_dir / "config.secrets.json").is_file():
        return "config/config.secrets.json is present. This host does not load exchange keys."
    live = sorted(path.name for path in config_dir.glob("*.live.json"))
    if live:
        return f"config/{live[0]} is present. This host does not run a live config."
    for relative in PAPER_CONFIGS:
        path = base / relative
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return f"Could not read {relative.as_posix()}."
        if isinstance(payload, dict) and payload.get("dry_run") is False:
            return f"{relative.as_posix()} has dry_run set to false."
    return None


def load_state(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def save_state(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def evaluate(
    previous: Mapping,
    results: Mapping[str, bool],
    *,
    now: datetime,
    paper: str | None,
) -> tuple[dict, list[str]]:
    state: dict = {}
    messages: list[str] = []
    for name, up in results.items():
        slot, message = transition(
            previous.get(name) if isinstance(previous.get(name), dict) else None,
            up=up,
            now=now,
            down_text=format_error(name, "The process stopped answering on localhost."),
            still_text=format_error(name, "The process is still not answering on localhost."),
            up_text=f"TradeMate {name} is answering again.",
        )
        state[name] = slot
        if message:
            messages.append(message)
    slot, message = transition(
        previous.get("paper") if isinstance(previous.get("paper"), dict) else None,
        up=paper is None,
        now=now,
        down_text=format_error("paper", paper or "Paper-only settings failed."),
        still_text=format_error("paper", paper or "Paper-only settings are still off."),
        up_text="TradeMate is back to paper-only settings.",
        confirm=1,
    )
    state["paper"] = slot
    if message:
        messages.append(message)
    return state, messages


def run(
    environ: Mapping[str, str] | None = None,
    *,
    opener: Callable[..., object] | None = None,
    state_path: Path = STATE_PATH,
    root: Path | None = None,
    now: datetime | None = None,
) -> int:
    env = dict(os.environ if environ is None else environ)
    moment = now or datetime.now(timezone.utc)
    client = opener or urllib.request.urlopen
    results = {
        item.name: probe_status(item.url, client) in item.accept
        for item in PROBES
    }
    problem = paper_problem(env, root)
    previous = load_state(state_path)
    state, messages = evaluate(previous, results, now=moment, paper=problem)
    save_state(state_path, state)
    notifier = make_notifier(env)
    for message in messages:
        print(message, flush=True)
        notifier.send(message)
    healthy = all(results.values()) and problem is None
    return 0 if healthy else 1


def main() -> None:
    raise SystemExit(run())


if __name__ == "__main__":
    main()
