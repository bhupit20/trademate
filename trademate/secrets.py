"""Resolve exchange credentials without writing them back to disk.

Precedence, highest first:

1. ``FREQTRADE__EXCHANGE__KEY`` / ``SECRET`` / ``PASSWORD`` / ``NAME``
2. ``TRADEMATE_EXCHANGE_KEY`` / ``SECRET`` / ``PASSWORD`` and ``TRADEMATE_EXCHANGE``
3. ``config/config.secrets.json`` (or a secrets file already passed on the command line)
4. Whatever is already in the configuration file

Empty strings count as missing. This module never logs secret values.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Mapping

SECRET_FILENAMES = ("config.secrets.json",)


def load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return data


def deep_merge(base: dict, override: dict) -> dict:
    merged = dict(base)
    for key, value in override.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = deep_merge(current, value)
        else:
            merged[key] = value
    return merged


def nonempty(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    return text or None


def apply_env(config: dict, environ: Mapping[str, str]) -> dict:
    """Overlay exchange credentials from the environment. Does not mutate ``config``."""
    cfg = json.loads(json.dumps(config))  # plain JSON copy; configs we load are JSON
    exchange = dict(cfg.get("exchange") or {})

    def pick(freqtrade_name: str, trademate_name: str) -> str | None:
        return nonempty(environ.get(freqtrade_name)) or nonempty(environ.get(trademate_name))

    key = pick("FREQTRADE__EXCHANGE__KEY", "TRADEMATE_EXCHANGE_KEY")
    secret = pick("FREQTRADE__EXCHANGE__SECRET", "TRADEMATE_EXCHANGE_SECRET")
    password = pick("FREQTRADE__EXCHANGE__PASSWORD", "TRADEMATE_EXCHANGE_PASSWORD")
    name = pick("FREQTRADE__EXCHANGE__NAME", "TRADEMATE_EXCHANGE")
    if key is not None:
        exchange["key"] = key
    if secret is not None:
        exchange["secret"] = secret
    if password is not None:
        exchange["password"] = password
    if name is not None:
        exchange["name"] = name
    cfg["exchange"] = exchange

    dry = nonempty(environ.get("FREQTRADE__DRY_RUN"))
    if dry is not None:
        cfg["dry_run"] = dry.lower() in {"1", "true", "yes", "on"}
    return cfg


def env_exports(environ: Mapping[str, str]) -> dict[str, str]:
    """Map TradeMate env vars onto the names the trading engine already reads.

    Existing ``FREQTRADE__*`` values are left untouched. Nothing is written to disk.
    """
    mapping = {
        "TRADEMATE_EXCHANGE_KEY": "FREQTRADE__EXCHANGE__KEY",
        "TRADEMATE_EXCHANGE_SECRET": "FREQTRADE__EXCHANGE__SECRET",
        "TRADEMATE_EXCHANGE_PASSWORD": "FREQTRADE__EXCHANGE__PASSWORD",
        "TRADEMATE_EXCHANGE": "FREQTRADE__EXCHANGE__NAME",
    }
    exports: dict[str, str] = {}
    for source, dest in mapping.items():
        value = nonempty(environ.get(source))
        if value and not nonempty(environ.get(dest)):
            exports[dest] = value
    return exports


def find_secrets_file(config_paths: list[Path]) -> Path | None:
    """Return a gitignored secrets file sitting next to the first config, if it exists."""
    candidates: list[Path] = []
    if config_paths:
        first = config_paths[0]
        for name in SECRET_FILENAMES:
            candidates.append(first.parent / name)
    for name in SECRET_FILENAMES:
        candidates.append(Path("config") / name)
    seen: set[Path] = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if candidate.is_file():
            return candidate
    return None


def merge_files(paths: list[Path]) -> dict:
    merged: dict = {}
    for path in paths:
        merged = deep_merge(merged, load_json(path))
    return merged
