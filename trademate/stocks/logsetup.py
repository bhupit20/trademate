"""Line-buffered log for the stock engine.

``user_data/logs/stocks.log`` is flushed after every record so a Cloudflare
block shows up immediately, including when stdout is fully buffered.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path


class _FlushingFileHandler(logging.FileHandler):
    def _open(self):
        return open(self.baseFilename, self.mode, encoding=self.encoding or "utf-8", buffering=1)

    def emit(self, record: logging.LogRecord) -> None:
        super().emit(record)
        self.flush()


def configure_stock_logging(path: Path | None = None) -> Path:
    """Attach one flushed file handler and a stderr handler. Safe to call twice."""
    target = path or Path("user_data/logs/stocks.log")
    target.parent.mkdir(parents=True, exist_ok=True)
    log = logging.getLogger("trademate.stocks")
    log.setLevel(logging.INFO)
    already = any(isinstance(handler, logging.FileHandler) and Path(handler.baseFilename) == target.resolve() for handler in log.handlers)
    if not already:
        file_handler = _FlushingFileHandler(target, encoding="utf-8")
        file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        log.addHandler(file_handler)
    if not any(isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler) for handler in log.handlers):
        stream = logging.StreamHandler(sys.stderr)
        stream.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        log.addHandler(stream)
    try:
        sys.stdout.reconfigure(line_buffering=True)
        sys.stderr.reconfigure(line_buffering=True)
    except (AttributeError, OSError):
        pass
    return target
