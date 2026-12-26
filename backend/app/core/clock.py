from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

_clock_override: Callable[[], datetime] | None = None


def now_utc() -> datetime:
    if _clock_override is not None:
        dt = _clock_override()
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    return datetime.now(UTC)


def set_clock_override(fn: Callable[[], datetime] | None) -> None:
    """For backend test fixtures only. Never exposed via an API endpoint."""
    global _clock_override
    _clock_override = fn


def local_date_for(instant: datetime, timezone_name: str) -> date:
    tz = ZoneInfo(timezone_name)
    return instant.astimezone(tz).date()


def local_day_bounds_utc(work_date: date, timezone_name: str) -> tuple[datetime, datetime]:
    """Return [start_utc, end_utc) for a property-local calendar date."""
    tz = ZoneInfo(timezone_name)
    start_local = datetime.combine(work_date, time.min, tzinfo=tz)
    end_local = datetime.combine(work_date + timedelta(days=1), time.min, tzinfo=tz)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def local_datetime_utc(work_date: date, local_time_hhmm: str, timezone_name: str) -> datetime:
    tz = ZoneInfo(timezone_name)
    h_str, m_str = local_time_hhmm.split(":")
    t = time(hour=int(h_str), minute=int(m_str))
    return datetime.combine(work_date, t, tzinfo=tz).astimezone(UTC)


def parse_hhmm(value: str) -> tuple[int, int]:
    parts = value.split(":")
    if len(parts) != 2:
        raise ValueError("Expected HH:MM")
    h, m = int(parts[0]), int(parts[1])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError("Time must be between 00:00 and 23:59")
    return h, m
