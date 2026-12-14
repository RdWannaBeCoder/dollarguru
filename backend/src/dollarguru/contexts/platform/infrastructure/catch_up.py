"""Scheduler catch-up after sleep (ADR-021, docs/specs/M0.6.md §4.6).

Runs inside `worker run` next to Procrastinate's own periodic deferrer: once at start, then every
minute of wall-clock time. For each periodic task it reads the newest slot Procrastinate recorded
in `procrastinate_periodic_defers` and, if a newer slot was missed, defers the latest one through
Procrastinate's `defer_periodic_job`. That call is idempotent per (task, periodic id, slot), so
this loop, Procrastinate's deferrer and other workers can never run the same slot twice.

A wall-clock jump between ticks (the host slept, or the stack was stopped) is logged as
`host_resumed`; whenever something was deferred, an `ops_run(kind='catch_up')` row records it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import procrastinate
from procrastinate import exceptions as procrastinate_errors
from procrastinate.periodic import PeriodicTask

from dollarguru.contexts.platform.domain.schedule import (
    CatchUp,
    PeriodicSpec,
    missed_slot,
    wall_clock_gap,
)
from dollarguru.core.clock import Clock

log = logging.getLogger(__name__)

INTERVAL_SECONDS = 60.0
DEFAULT_POLICY: CatchUp = "latest"
_LAST_DEFERRED = (
    "SELECT task_name, periodic_id, max(defer_timestamp) AS ts "
    "FROM procrastinate_periodic_defers GROUP BY task_name, periodic_id"
)

Recorder = Callable[[Mapping[str, object]], Awaitable[None]]


def spec_of(task: PeriodicTask[Any, Any, Any], policy: CatchUp) -> PeriodicSpec:
    return PeriodicSpec(
        task_name=task.task.name,
        periodic_id=task.periodic_id,
        cron=task.cron,
        tz=task.tzinfo or ZoneInfo("UTC"),
        catch_up=policy,
    )


class CatchUpLoop:
    def __init__(
        self,
        app: procrastinate.App,
        clock: Clock,
        *,
        policies: Mapping[str, CatchUp] | None = None,
        record: Recorder | None = None,
    ) -> None:
        self._app = app
        self._clock = clock
        self._policies: dict[str, CatchUp] = dict(policies or {})
        self._record = record
        self._last_tick: datetime | None = None

    def _tasks(self) -> list[PeriodicTask[Any, Any, Any]]:
        return list(self._app.periodic_registry.periodic_tasks.values())

    async def _last_deferred(self) -> dict[tuple[str, str], int]:
        rows = await self._app.connector.execute_query_all_async(_LAST_DEFERRED)
        return {(r["task_name"], r["periodic_id"]): int(r["ts"]) for r in rows}

    async def tick(self) -> list[dict[str, object]]:
        """One pass: defer the latest missed slot of each task. Returns what was deferred."""
        now = self._clock.now()
        gap = (
            None
            if self._last_tick is None
            else wall_clock_gap(self._last_tick, now, INTERVAL_SECONDS)
        )
        self._last_tick = now
        if gap is not None:
            log.info("host_resumed after %.0f s away; checking for missed periodic jobs", gap)
        last = await self._last_deferred()
        deferred: list[dict[str, object]] = []
        for task in self._tasks():
            policy = self._policies.get(task.task.name, DEFAULT_POLICY)
            spec = spec_of(task, policy)
            slot = missed_slot(spec, now, last.get((spec.task_name, spec.periodic_id)))
            if slot is None:
                continue
            kwargs: dict[str, Any] = dict(task.configure_kwargs)
            task_kwargs: dict[str, Any] = dict(kwargs.get("task_kwargs") or {})
            kwargs["task_kwargs"] = {**task_kwargs, "timestamp": slot}
            deferrer = task.task.configure(**kwargs)
            try:
                job_id = await deferrer.job_manager.defer_periodic_job(
                    job=deferrer.job, periodic_id=spec.periodic_id, defer_timestamp=slot
                )
            except procrastinate_errors.AlreadyEnqueued:
                continue  # a run is already waiting; it covers this slot too
            if job_id is None:
                continue  # another deferrer took this slot first
            log.info("caught up %s (%s) for slot %d", spec.task_name, spec.periodic_id, slot)
            deferred.append({"task": spec.task_name, "periodic_id": spec.periodic_id, "slot": slot})
        if deferred and self._record is not None:
            detail: dict[str, object] = {"deferred": deferred}
            if gap is not None:
                detail["away_seconds"] = int(gap)
            await self._record(detail)
        return deferred

    async def run_forever(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("scheduler catch-up pass failed; retrying in a minute")
            await asyncio.sleep(INTERVAL_SECONDS)
