"""Defer a background job in the caller's transaction (ADR-003, docs/specs/M0.5.md §4.2).

Producers call `defer(session, ...)` inside their household or system scope, so the job exists
if and only if their transaction commits. Producers never import Procrastinate.
"""

from __future__ import annotations

from collections.abc import Mapping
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
    ) -> int: ...


async def defer(
    jobs: JobQueue,
    task_name: str,
    *,
    queue: str = "default",
    queueing_lock: str | None = None,
    **args: object,
) -> int:
    """Enqueue `task_name(**args)`; returns the job id. Args are checked by check_job_args."""
    return await jobs.defer(
        task_name, check_job_args(args), queue=queue, queueing_lock=queueing_lock
    )
