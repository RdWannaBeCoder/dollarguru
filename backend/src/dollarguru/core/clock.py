"""Clock abstraction. The only module in core allowed to read the wall clock.

Application code takes a `Clock`; engines never do, they receive `as_of` (CLAUDE.md #3).
"Today" is always computed in the household's time zone, never the server's: a transaction at
11 pm in Toronto belongs to that Toronto day even though it is already tomorrow in UTC.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from dollarguru.core.errors import NaiveDatetimeError

# The household is in Ontario (docs/00-overview.md, household setup).
HOUSEHOLD_TZ_DEFAULT = ZoneInfo("America/Toronto")


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def ensure_utc(value: datetime, field: str) -> datetime:
    """Require a timezone-aware datetime and normalise it to UTC."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise NaiveDatetimeError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def epoch_millis(value: datetime) -> int:
    """Whole milliseconds since the Unix epoch, computed without floats."""
    return (ensure_utc(value, "value") - _EPOCH) // timedelta(milliseconds=1)


class Clock(Protocol):
    def now(self) -> datetime:
        """The current instant, timezone-aware, in UTC."""
        ...

    def today(self, tz: ZoneInfo = HOUSEHOLD_TZ_DEFAULT) -> date:
        """The calendar date at this instant in `tz`."""
        ...


class SystemClock:
    """The real wall clock."""

    def now(self) -> datetime:
        return datetime.now(UTC)

    def today(self, tz: ZoneInfo = HOUSEHOLD_TZ_DEFAULT) -> date:
        return self.now().astimezone(tz).date()


class FixedClock:
    """Always returns the same instant. For tests and for replaying a past run."""

    def __init__(self, at: datetime) -> None:
        self._at = ensure_utc(at, "at")

    def now(self) -> datetime:
        return self._at

    def today(self, tz: ZoneInfo = HOUSEHOLD_TZ_DEFAULT) -> date:
        return self._at.astimezone(tz).date()


class SteppingClock:
    """Starts at `start` and advances by `step` after every `now()` call. For tests."""

    def __init__(self, start: datetime, step: timedelta) -> None:
        if step < timedelta(0):
            raise ValueError("step must not be negative")
        self._next = ensure_utc(start, "start")
        self._step = step

    def now(self) -> datetime:
        current = self._next
        self._next = current + self._step
        return current

    def today(self, tz: ZoneInfo = HOUSEHOLD_TZ_DEFAULT) -> date:
        return self._next.astimezone(tz).date()
