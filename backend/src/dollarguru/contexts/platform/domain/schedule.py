"""Periodic jobs that a sleeping host missed (ADR-021 "run missed jobs once"; M0.6 §4.6). Pure.

Procrastinate's own deferrer looks back only 10 minutes when a worker starts, and a running
worker waits on the monotonic clock, which does not advance while the Docker VM sleeps. The
catch-up loop asks, by wall-clock time, for each periodic task: is there a scheduled slot newer
than the last one deferred? If so it defers the **latest** such slot once; older missed slots are
coalesced, because every task works out what to do from data, not from the slot.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from croniter import croniter

CatchUp = Literal["latest", "skip"]
NOTICEABLE_GAP_SECONDS = 300  # under 5 minutes is ordinary scheduling jitter


@dataclass(frozen=True, slots=True)
class PeriodicSpec:
    task_name: str
    periodic_id: str
    cron: str
    tz: ZoneInfo
    catch_up: CatchUp = "latest"


def latest_slot(spec: PeriodicSpec, now: datetime) -> int:
    """Unix timestamp of the most recent scheduled slot at or before `now` (aware datetime)."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    local = now.astimezone(spec.tz)
    it = croniter(spec.cron, local)
    if croniter.match(spec.cron, local.replace(microsecond=0)) and local.second == 0:
        return int(local.timestamp())
    return int(it.get_prev(float))


def missed_slot(spec: PeriodicSpec, now: datetime, last_deferred: int | None) -> int | None:
    """The slot to defer now, or None.

    `last_deferred` is the newest `defer_timestamp` Procrastinate recorded for the task (None if
    it never ran on this database). A task that never ran gets its latest slot, so a fresh host
    runs everything once.
    """
    if spec.catch_up == "skip":
        return None
    slot = latest_slot(spec, now)
    if last_deferred is not None and slot <= last_deferred:
        return None
    return slot


def wall_clock_gap(previous: datetime, now: datetime, expected_seconds: float) -> float | None:
    """Seconds the host was away (asleep or stopped) between two loop ticks, if noticeable."""
    gap = (now - previous).total_seconds() - expected_seconds
    return gap if gap > NOTICEABLE_GAP_SECONDS else None
