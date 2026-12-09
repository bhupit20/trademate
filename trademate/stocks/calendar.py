"""NSE cash session clock. No orders are sent outside the regular session.

Times are India Standard Time (no daylight saving). The regular session is
09:15–15:30. 09:00–09:15 is the pre-open: orders may be queued and are not
filled. MIS positions are flattened at the configured square-off (default
15:15), which is still inside the regular session. Weekends and the holiday
file are closed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True)
class Session:
    phase: str  # regular, preopen, holiday, closed
    reason: str
    square_off_mis: bool
    label: str

    @property
    def tradable(self) -> bool:
        return self.phase == "regular"


def _hhmm(value: str) -> time:
    hour, minute = value.strip().split(":")
    return time(int(hour), int(minute))


def load_holidays(path: str | Path | None) -> set[str]:
    """Return YYYY-MM-DD dates the cash market does not trade."""
    if path is None:
        return set()
    file = Path(path)
    if not file.is_file():
        return set()
    payload = json.loads(file.read_text(encoding="utf-8"))
    dates: set[str] = set()
    rows = payload.get("holidays", payload if isinstance(payload, list) else [])
    for row in rows:
        if isinstance(row, str):
            dates.add(row[:10])
        elif isinstance(row, dict) and row.get("date"):
            dates.add(str(row["date"])[:10])
    return dates


class MarketCalendar:
    def __init__(
        self,
        holidays: set[str] | None = None,
        *,
        preopen: str = "09:00",
        open_at: str = "09:15",
        close_at: str = "15:30",
        mis_square_off: str = "15:15",
    ) -> None:
        self.holidays = set(holidays or ())
        self.preopen = _hhmm(preopen)
        self.open_at = _hhmm(open_at)
        self.close_at = _hhmm(close_at)
        self.mis_square_off = _hhmm(mis_square_off)
        if not (self.preopen <= self.open_at < self.mis_square_off < self.close_at):
            raise ValueError("market times must run pre-open, then open, square-off, then close")

    def status(self, now: datetime) -> Session:
        local = now.astimezone(IST) if now.tzinfo else now.replace(tzinfo=IST)
        if local.weekday() >= 5:
            return Session("closed", "weekend", False, "Market closed")
        if local.date().isoformat() in self.holidays:
            return Session("holiday", "NSE holiday", False, "Market holiday")
        clock = local.timetz().replace(tzinfo=None)
        if self.preopen <= clock < self.open_at:
            return Session("preopen", "pre-open", False, "Pre-open")
        if self.open_at <= clock < self.close_at:
            square = clock >= self.mis_square_off
            label = "MIS square-off" if square else "Market open"
            return Session("regular", "regular session", square, label)
        return Session("closed", "outside NSE cash hours", False, "Market closed")
