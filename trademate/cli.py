"""TradeMate command line.

Every subcommand is handed to the trading engine. ``trade`` with a live
configuration (``dry_run`` false, and no ``--dry-run`` flag) is refused until
:func:`trademate.preflight.run_preflight` passes. ``live-check`` runs the same
checks and exits without starting the bot.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from .preflight import PreflightReport, run_preflight
from .secrets import apply_env, env_exports, find_secrets_file, merge_files

_VALUE_FLAGS = {
    "-c",
    "--config",
    "--userdir",
    "--strategy",
    "-s",
    "--strategy-path",
    "--logfile",
    "--db-url",
    "--sd-notify",
    "--pairs",
    "--timeframe",
    "--timerange",
    "--datadir",
    "--fee",
    "--export",
    "--export-filename",
    "--log-file",
}


@dataclass(frozen=True)
class Invocation:
    action: str  # delegate, live-check, blocked
    argv: tuple[str, ...]
    report: PreflightReport | None
    env_updates: tuple[tuple[str, str], ...]


def _flag_values(argv: list[str], names: set[str]) -> list[str]:
    values: list[str] = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in names and index + 1 < len(argv):
            values.append(argv[index + 1])
            index += 2
            continue
        for name in names:
            prefix = name + "="
            if arg.startswith(prefix):
                values.append(arg[len(prefix) :])
        index += 1
    return values


def command_name(argv: list[str]) -> str | None:
    skip = False
    for arg in argv:
        if skip:
            skip = False
            continue
        if arg in _VALUE_FLAGS:
            skip = True
            continue
        if arg.startswith("-"):
            continue
        return arg
    return None


def _config_paths(argv: list[str]) -> list[Path]:
    return [Path(value) for value in _flag_values(argv, {"-c", "--config"})]


def prepare_invocation(argv: list[str], environ: Mapping[str, str]) -> Invocation:
    """Decide whether to delegate, print a live check, or refuse to start."""
    command = command_name(argv)
    paths = _config_paths(argv)
    if command in {"trade", "live-check"} and not paths and Path("config.json").is_file():
        paths = [Path("config.json")]
    if command == "live-check" and not paths:
        report = PreflightReport(False, ("Pass --config with the configuration to check.",), ())
        return Invocation("live-check", tuple(argv), report, ())
    extra: list[Path] = []
    merged: dict = {}
    load_error: str | None = None
    if paths and command in {"trade", "live-check"}:
        try:
            merged = merge_files(paths)
            secrets = find_secrets_file(paths)
            already = {path.resolve() for path in paths if path.exists()}
            if secrets is not None and secrets.resolve() not in already:
                merged = merge_files([*paths, secrets])
                extra.append(secrets)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            load_error = f"Could not read configuration: {exc}"
    if load_error:
        report = PreflightReport(False, (load_error,), ())
        action = "live-check" if command == "live-check" else "blocked"
        return Invocation(action, tuple(argv), report, ())
    merged = apply_env(merged, environ)

    strategy = _flag_values(argv, {"-s", "--strategy"})
    userdir = _flag_values(argv, {"--userdir"})
    if strategy:
        merged["strategy"] = strategy[-1]
    if userdir:
        merged["user_data_dir"] = userdir[-1]
    if "--dry-run" in argv:
        merged["dry_run"] = True

    exports = tuple(env_exports(environ).items())
    forwarded = list(argv)
    for path in extra:
        forwarded.extend(["--config", str(path)])

    needs_check = command == "live-check" or (command == "trade" and merged.get("dry_run", True) is False)
    if not needs_check:
        return Invocation("delegate", tuple(forwarded), None, exports)

    report = run_preflight(merged, environ=environ)
    if command == "live-check":
        return Invocation("live-check", tuple(forwarded), report, exports)
    if not report.ok:
        return Invocation("blocked", tuple(forwarded), report, ())
    return Invocation("delegate", tuple(forwarded), report, exports)


def _print_report(report: PreflightReport, *, passed_label: str) -> None:
    for warning in report.warnings:
        print(f"TradeMate preflight warning: {warning}", file=sys.stderr)
    if report.ok:
        print(passed_label)
        return
    for error in report.errors:
        print(f"TradeMate preflight: {error}", file=sys.stderr)


def main(argv: list[str] | None = None) -> None:
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "alerts":
        from .bridge import main as alerts_main

        raise SystemExit(alerts_main(argv[1:]))
    if argv and argv[0] == "stocks":
        from .stocks.cli import main as stocks_main

        raise SystemExit(stocks_main(argv[1:]))
    from .risk_api import install_api_extension

    install_api_extension()
    prepared = prepare_invocation(list(argv), __import__("os").environ)
    if prepared.action == "blocked" and prepared.report is not None:
        _print_report(prepared.report, passed_label="")
        raise SystemExit(2)
    if prepared.action == "live-check" and prepared.report is not None:
        _print_report(
            prepared.report,
            passed_label="TradeMate preflight passed. Live trading is still off until you run trade.",
        )
        raise SystemExit(0 if prepared.report.ok else 2)

    import os

    for key, value in prepared.env_updates:
        os.environ.setdefault(key, value)
    if prepared.report is not None:
        for warning in prepared.report.warnings:
            print(f"TradeMate preflight warning: {warning}", file=sys.stderr)
        print("TradeMate preflight passed.")

    sys.argv = [sys.argv[0], *prepared.argv]
    if command_name(list(prepared.argv)) == "trade":
        from .bridge import maybe_start

        maybe_start()
    from freqtrade.main import main as freqtrade_main

    freqtrade_main()


if __name__ == "__main__":
    main()
