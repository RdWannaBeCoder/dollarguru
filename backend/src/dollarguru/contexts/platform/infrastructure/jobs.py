"""Procrastinate wiring (docs/specs/M0.5.md §4.2).

- `SqlJobQueue` defers a job on the caller's SQLAlchemy connection (dg_app, defer-only grants),
  so the job commits or rolls back with the caller's data (ADR-003).
- `build_app` makes the worker's Procrastinate app on the dg_queue role and collects every
  context's task blueprint.
- `WorkerResources` holds the per-role session factories job handlers use: a handler never runs
  queries on the queue connection.

The SQL function name is Procrastinate's (`procrastinate_defer_jobs_v2`, vendored schema
3.12.0); a test pins it, and upgrading Procrastinate means revisiting this file.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime

import procrastinate
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.domain.jobs import JobArg
from dollarguru.core.clock import Clock
from dollarguru.db.engine import SessionFactory
from dollarguru.db.settings import libpq_url

# A job deferred for later takes its lock as a 'mutex': it holds it only once due. With the default
# ('ordered'), a sync waiting two hours would hold back every other sync of its connection.
_DEFER = text(
    "SELECT (procrastinate_defer_jobs_v2(ARRAY[ROW(:queue, :task, 0, :lock, :queueing_lock, "
    "CAST(:args AS jsonb), CAST(:scheduled_at AS timestamptz), "
    "CASE WHEN CAST(:scheduled_at AS timestamptz) IS NULL THEN 'ordered' ELSE 'mutex' END"
    "::procrastinate_lock_mode)"
    "::procrastinate_job_to_defer_v2]))[1]"
)


class SqlJobQueue:
    """Defers jobs inside an open SQLAlchemy transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def defer(
        self,
        task_name: str,
        args: Mapping[str, JobArg],
        *,
        queue: str,
        queueing_lock: str | None,
        lock: str | None = None,
        scheduled_at: datetime | None = None,
    ) -> int:
        result = await self._session.execute(
            _DEFER,
            {
                "queue": queue,
                "task": task_name,
                "queueing_lock": queueing_lock,
                "lock": lock,
                "args": json.dumps(dict(args), sort_keys=True),
                "scheduled_at": scheduled_at,
            },
        )
        return int(result.scalar_one())


@dataclass(frozen=True, slots=True)
class WorkerResources:
    """What job handlers may use. Set once by the worker entrypoint (or a test)."""

    app_sessions: SessionFactory  # dg_app: household scopes, system audit rows
    fx_sessions: SessionFactory  # dg_fx: fx_rate inserts only
    clock: Clock
    # M0.6: pings the outside "stack is up" check when the API and database are healthy.
    heartbeat: Callable[[], Awaitable[None]] | None = None
    # M1.1: dg_compact, for the /v1/sync log compaction (None: the task is a no-op).
    compact_sessions: SessionFactory | None = None


_resources: WorkerResources | None = None


def configure(resources: WorkerResources | None) -> None:
    global _resources  # noqa: PLW0603 - one process-wide set of pools, set at startup
    _resources = resources


def resources() -> WorkerResources:
    if _resources is None:
        raise RuntimeError("worker resources are not configured")
    return _resources


def build_app(
    queue_url: str, blueprints: Mapping[str, procrastinate.Blueprint]
) -> procrastinate.App:
    """A Procrastinate app on the dg_queue role with every context's tasks, namespaced."""
    app = procrastinate.App(
        connector=procrastinate.PsycopgConnector(
            conninfo=libpq_url(queue_url), min_size=1, max_size=4
        )
    )
    for namespace, blueprint in blueprints.items():
        app.add_tasks_from(blueprint, namespace=namespace)
    return app
