"""SQL behind the console's operator views (docs/specs/M0.8.md §3.3-§3.6).

`SqlOpsReader` runs on a `dg_ops` session (read only, system data, column-limited grants).
`SqlAuditReader` runs on whatever scope it is given: `dg_ops` sees the system chain only,
`dg_app` in a household scope sees that household's chain only (RLS decides, not this code).
`SqlJobControl` runs on `dg_jobctl`, which can only execute `ops_retry_job` / `ops_cancel_job`.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.application.ops import (
    AuditFilter,
    AuditPage,
    AuditRowView,
    JobFilter,
    JobRow,
    JobsView,
)
from dollarguru.contexts.platform.domain.audit import display_meta
from dollarguru.contexts.platform.domain.ops_health import HealthSnapshot, OpsRun, PeriodicTask

# The periodic tasks the worker registers, with how often each should run (worker.py, tasks.py).
PERIODIC_INTERVALS: Mapping[str, timedelta] = {
    "identity:purge_auth": timedelta(hours=1),
    # Weekdays at 17:15 Toronto: Friday's run must last until Monday, so allow three days.
    "platform:fx_refresh_boc": timedelta(days=3),
}
_WINDOWS = {"1h": timedelta(hours=1), "24h": timedelta(hours=24), "7d": timedelta(days=7)}


async def _scalar(s: AsyncSession, sql: str, **params: Any) -> Any:
    return (await s.execute(text(sql), params)).scalar_one_or_none()


class SqlOpsReader:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def health_snapshot(self, expected_revision: str, now: datetime) -> HealthSnapshot:
        s = self._s
        version = await _scalar(s, "SHOW server_version")
        revision = await _scalar(s, "SELECT version_num FROM alembic_version")
        beats = (
            (await s.execute(text("SELECT last_heartbeat FROM procrastinate_workers")))
            .scalars()
            .all()
        )
        todo = (
            await s.execute(
                text(
                    "SELECT count(*) AS n, min(coalesce(j.scheduled_at, e.at)) AS oldest "
                    "FROM procrastinate_jobs j LEFT JOIN LATERAL (SELECT min(at) AS at "
                    "FROM procrastinate_events WHERE job_id = j.id) e ON true "
                    "WHERE j.status = 'todo'"
                )
            )
        ).one()
        failed = await _scalar(
            s,
            "SELECT count(DISTINCT job_id) FROM procrastinate_events "
            "WHERE type = 'failed' AND at > :since",
            since=now - timedelta(hours=24),
        )
        periodic: list[PeriodicTask] = []
        for name, interval in PERIODIC_INTERVALS.items():
            ts = await _scalar(
                s,
                "SELECT max(defer_timestamp) FROM procrastinate_periodic_defers "
                "WHERE task_name = :t",
                t=name,
            )
            last = datetime.fromtimestamp(int(ts), UTC) if ts is not None else None
            periodic.append(PeriodicTask(name, interval, last))
        outbox = (
            await s.execute(
                text(
                    "SELECT count(*) AS n, min(created_at) AS oldest FROM outbox_event "
                    "WHERE processed_at IS NULL"
                )
            )
        ).one()
        fx_latest = await _scalar(s, "SELECT max(as_of) FROM fx_rate WHERE source = 'boc_valet'")
        return HealthSnapshot(
            server_version=str(version),
            revision=revision,
            expected_revision=expected_revision,
            worker_heartbeats=list(beats),
            todo_count=int(todo.n),
            oldest_todo_at=todo.oldest,
            failed_24h=int(failed or 0),
            periodic=periodic,
            outbox_unprocessed=int(outbox.n),
            outbox_oldest_at=outbox.oldest,
            fx_latest=fx_latest,
            ops_runs=await self._ops_runs(),
        )

    async def _ops_runs(self) -> dict[str, OpsRun] | None:
        """M0.6's ops_run, when it exists (docs/specs/M0.8.md §9)."""
        if await _scalar(self._s, "SELECT to_regclass('public.ops_run') IS NOT NULL") is not True:
            return None
        rows = await self._s.execute(
            text(
                "SELECT DISTINCT ON (kind) kind, status, started_at, finished_at FROM ops_run "
                "ORDER BY kind, started_at DESC"
            )
        )
        return {r.kind: OpsRun(r.kind, r.status, r.started_at, r.finished_at) for r in rows}

    async def jobs(self, flt: JobFilter, now: datetime) -> JobsView:
        s = self._s
        where = ["true"]
        params: dict[str, Any] = {"limit": flt.limit + 1}
        if flt.status:
            where.append("j.status = CAST(:status AS procrastinate_job_status)")
            params["status"] = flt.status
        if flt.queue:
            where.append("j.queue_name = :queue")
            params["queue"] = flt.queue
        if flt.task:
            where.append("j.task_name = :task")
            params["task"] = flt.task
        if flt.before_id is not None:
            where.append("j.id < :before")
            params["before"] = flt.before_id
        # Only fixed fragments are joined; every value is a bound parameter.
        # Only fixed fragments are joined into the SQL; every value is a bound parameter.
        sql = (
            "SELECT j.id, j.task_name, j.queue_name, j.status::text AS status, j.attempts, "  # noqa: S608
            "j.scheduled_at, e.at AS last_event_at FROM procrastinate_jobs j "
            "LEFT JOIN LATERAL (SELECT max(at) AS at FROM procrastinate_events "
            "WHERE job_id = j.id) e ON true "
            f"WHERE {' AND '.join(where)} ORDER BY j.id DESC LIMIT :limit"
        )
        rows = (await s.execute(text(sql), params)).all()
        more = len(rows) > flt.limit
        rows = rows[: flt.limit]
        counts: dict[str, dict[str, int]] = {}
        for label, window in _WINDOWS.items():
            result = await s.execute(
                text(
                    "SELECT j.status::text AS status, count(*) AS n FROM procrastinate_jobs j "
                    "WHERE EXISTS (SELECT 1 FROM procrastinate_events e WHERE e.job_id = j.id "
                    "AND e.at > :since) GROUP BY j.status"
                ),
                {"since": now - window},
            )
            counts[label] = {r.status: int(r.n) for r in result}
        queues = (
            (await s.execute(text("SELECT DISTINCT queue_name FROM procrastinate_jobs ORDER BY 1")))
            .scalars()
            .all()
        )
        tasks = (
            (await s.execute(text("SELECT DISTINCT task_name FROM procrastinate_jobs ORDER BY 1")))
            .scalars()
            .all()
        )
        return JobsView(
            rows=[
                JobRow(
                    r.id,
                    r.task_name,
                    r.queue_name,
                    r.status,
                    r.attempts,
                    r.scheduled_at,
                    r.last_event_at,
                )
                for r in rows
            ],
            counts=counts,
            queues=list(queues),
            tasks=list(tasks),
            next_before_id=rows[-1].id if more and rows else None,
        )


class SqlAuditReader:
    """One page of the chain visible in the session's scope, newest first."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def page(self, flt: AuditFilter) -> AuditPage:
        where = ["household_id IS NOT DISTINCT FROM app_household()"]
        params: dict[str, Any] = {"limit": flt.limit + 1}
        if flt.action:
            where.append("action = :action")
            params["action"] = flt.action
        if flt.actor:
            where.append("actor = :actor")
            params["actor"] = flt.actor
        if flt.target_kind:
            where.append("target_kind = :tk")
            params["tk"] = flt.target_kind
        if flt.since:
            where.append("at >= :since")
            params["since"] = flt.since
        if flt.until:
            where.append("at < :until")
            params["until"] = flt.until
        if flt.before_id is not None:
            where.append("id < :before")
            params["before"] = flt.before_id
        sql = (
            "SELECT id, at, actor, action, target_kind, target_id, meta FROM audit_log "  # noqa: S608
            f"WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT :limit"
        )
        rows = (await self._s.execute(text(sql), params)).all()
        more = len(rows) > flt.limit
        rows = rows[: flt.limit]
        return AuditPage(
            rows=[
                AuditRowView(
                    r.id,
                    r.at,
                    r.actor,
                    r.action,
                    r.target_kind,
                    r.target_id,
                    display_meta(r.meta or {}),
                )
                for r in rows
            ],
            next_before_id=rows[-1].id if more and rows else None,
        )


class SqlJobControl:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def retry(self, job_id: int, actor: str) -> bool:
        return bool(
            await _scalar(self._s, "SELECT ops_retry_job(:id, :actor)", id=job_id, actor=actor)
        )

    async def cancel(self, job_id: int, actor: str) -> bool:
        return bool(
            await _scalar(self._s, "SELECT ops_cancel_job(:id, :actor)", id=job_id, actor=actor)
        )
