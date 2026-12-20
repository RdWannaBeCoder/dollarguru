"""Defer a background job in the caller's transaction (ADR-003, docs/specs/M0.5.md §4.2).

Producers call `defer(session, ...)` inside their household or system scope, so the job exists
if and only if their transaction commits. Producers never import Procrastinate.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Protocol

from dollarguru.contexts.platform.domain.jobs import JobArg, check_job_args


class JobQueue(Protocol):
    async def defer(
        self,
        task_name: str,
        args: Mapping[str, JobArg],
        *,
        queue: str,
        queueing_lock: str | None,
        lock: str | None = None,
        scheduled_at: datetime | None = None,
    ) -> int: ...


async def defer(
    jobs: JobQueue,
    task_name: str,
    *,
    queue: str = "default",
    queueing_lock: str | None = None,
    lock: str | None = None,
    scheduled_at: datetime | None = None,
    **args: object,
) -> int:
    """Enqueue `task_name(**args)`; returns the job id. Args are checked by check_job_args.

    `queueing_lock`: at most one waiting job with that value. `lock`: jobs sharing it never run
    at the same time. `scheduled_at`: not before this time (None: now).
    """
    return await jobs.defer(
        task_name,
        check_job_args(args),
        queue=queue,
        queueing_lock=queueing_lock,
        lock=lock,
        scheduled_at=scheduled_at,
    )
