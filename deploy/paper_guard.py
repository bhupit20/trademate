#!/usr/bin/env python3
"""Stop a live command before it starts.

systemd runs every engine through this wrapper. Paper and dry-run commands
pass through. A live config, ``stocks live``, exchange keys, or
``TRADEMATE_WEBHOOK_LIVE=yes`` stops the process.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Mapping

DROP_KEYS = (
    "TRADEMATE_WEBHOOK_LIVE",
    "TRADEMATE_LIVE_CONFIRM",
    "TRADEMATE_STOCKS_LIVE_CONFIRM",
    "TRADEMATE_EXCHANGE_KEY",
    "TRADEMATE_EXCHANGE_SECRET",
    "TRADEMATE_EXCHANGE_PASSWORD",
    "FREQTRADE__EXCHANGE__KEY",
    "FREQTRADE__EXCHANGE__SECRET",
    "FREQTRADE__EXCHANGE__PASSWORD",
    "FREQTRADE__EXCHANGE__NAME",
)


def config_arguments(argv: list[str]) -> list[str]:
    found: list[str] = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in {"-c", "--config"} and index + 1 < len(argv):
            found.append(argv[index + 1])
            index += 2
            continue
        if arg.startswith("--config="):
            found.append(arg.split("=", 1)[1])
        index += 1
    return found


def _tokens(argv: list[str]) -> list[str]:
    return [Path(arg).name if "/" in arg else arg for arg in argv]


def refuse_reason(argv: list[str], environ: Mapping[str, str], root: Path | None = None) -> str | None:
    """Return a sentence when this command must not run, else None."""
    if environ.get("TRADEMATE_WEBHOOK_LIVE") == "yes":
        return "TRADEMATE_WEBHOOK_LIVE must not be yes. This host stays on paper."
    blob = " ".join(argv)
    if ".live.json" in blob or "config.secrets.json" in blob:
        return "Live configs and exchange secret files are not used on this host."
    tokens = _tokens(argv)
    for index, token in enumerate(tokens[:-1]):
        if token == "stocks" and tokens[index + 1] == "live":
            return "trademate-cli stocks live is refused on this host."
    if "trade" in tokens and "--dry-run" not in argv:
        return "Crypto trade on this host includes --dry-run."
    base = root or Path.cwd()
    config_dir = base / "config"
    if (config_dir / "config.secrets.json").is_file():
        return "Remove config/config.secrets.json. This host does not load exchange keys."
    live = sorted(config_dir.glob("*.live.json"))
    if live:
        return f"Remove config/{live[0].name}. This host does not run a live config."
    for raw in config_arguments(argv):
        path = Path(raw)
        if not path.is_absolute():
            path = base / path
        reason = _file_is_live(path)
        if reason:
            return reason
    return None


def _file_is_live(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return f"Could not read {path.name}."
    if isinstance(payload, dict) and payload.get("dry_run") is False:
        return f"{path.name} has dry_run set to false. This host stays on paper."
    return None


def scrub_environ(environ: Mapping[str, str]) -> dict[str, str]:
    """Drop live-trading switches and force the engine's dry-run flag."""
    cleaned = {key: value for key, value in environ.items() if key not in DROP_KEYS}
    cleaned["FREQTRADE__DRY_RUN"] = "true"
    return cleaned


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "--":
        args = args[1:]
    if not args:
        print("usage: paper_guard.py -- command [args...]", file=sys.stderr)
        raise SystemExit(2)
    reason = refuse_reason(args, os.environ)
    if reason:
        print(f"TradeMate paper guard: {reason}", file=sys.stderr)
        raise SystemExit(1)
    os.execvpe(args[0], args, scrub_environ(os.environ))


if __name__ == "__main__":
    main()
