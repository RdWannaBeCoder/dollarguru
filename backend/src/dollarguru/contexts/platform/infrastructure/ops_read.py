"""SQL behind the console's operator views (docs/specs/M0.8.md §3.3-§3.6).

`SqlOpsReader` runs on a `dg_ops` session (read only, system data, column-limited grants).
`SqlAuditReader` runs on whatever scope it is given: `dg_ops` sees the system chain only,
`dg_app` in a household scope sees that household's chain only (RLS decides, not this code).
`SqlJobControl` runs on `dg_jobctl`, which can only execute `ops_retry_job` / `ops_cancel_job`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import TextClause, text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.application.ops import (
    ActivityEntry,
    ActivityPage,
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
_JOBS = text(
    "SELECT j.id, j.task_name, j.queue_name, j.status::text AS status, j.attempts, "
    "j.scheduled_at, e.at AS last_event_at FROM procrastinate_jobs j "
    "LEFT JOIN LATERAL (SELECT max(at) AS at FROM procrastinate_events "
    "WHERE job_id = j.id) e ON true "
    "WHERE (CAST(:status AS text) IS NULL OR j.status::text = CAST(:status AS text)) "
    "AND (CAST(:queue AS text) IS NULL OR j.queue_name = CAST(:queue AS text)) "
    "AND (CAST(:task AS text) IS NULL OR j.task_name = CAST(:task AS text)) "
    "AND (CAST(:before AS bigint) IS NULL OR j.id < CAST(:before AS bigint)) "
    "ORDER BY j.id DESC LIMIT :limit"
)
_AUDIT_PAGE = text(
    "SELECT id, at, actor, action, target_kind, target_id, meta FROM audit_log "
    "WHERE household_id IS NOT DISTINCT FROM app_household() "
    "AND (CAST(:action AS text) IS NULL OR action = CAST(:action AS text)) "
    "AND (CAST(:actor AS text) IS NULL OR actor = CAST(:actor AS text)) "
    "AND (CAST(:tk AS text) IS NULL OR target_kind = CAST(:tk AS text)) "
    "AND (CAST(:since AS timestamptz) IS NULL OR at >= CAST(:since AS timestamptz)) "
    "AND (CAST(:until AS timestamptz) IS NULL OR at < CAST(:until AS timestamptz)) "
    "AND (CAST(:before AS bigint) IS NULL OR id < CAST(:before AS bigint)) "
    "ORDER BY id DESC LIMIT :limit"
)
# Who acted and when is every owner's to read; what it was about only if they can see it
# (M1.12 §3.3). Each EXISTS runs under the reader's own row policies. A kind that isn't named
# here counts as out of sight, so a new one has to be added on purpose.
_OPEN_KINDS = (
    "'household', 'person', 'membership', 'household_invitation', 'category', 'budget', "
    "'app_user', 'auth_device', 'auth_session', "
    "'auth_session_family', 'webauthn_credential', 'console_page'"
)
_LOOKED_UP = (
    "account", "txn", "txn_duplicate_review", "data_quality_finding", "transfer_link", "rule",
    "ledger_edit", "connection", "link_suggestion", "link_session", "import_batch", "document",
    "consent",
)  # fmt: skip


def _exists(table: str, ident: str) -> str:
    return f"EXISTS (SELECT 1 FROM {table} x WHERE x.id::text = {ident})"  # noqa: S608  # nosec B608


_IN_SIGHT = (
    "(g.actor = 'user:' || app_user_id()::text OR (CASE "
    f"WHEN g.target_kind IS NULL OR g.target_kind IN ({_OPEN_KINDS}) THEN true "
    + " ".join(f"WHEN g.target_kind = '{t}' THEN {_exists(t, 'g.target_id')}" for t in _LOOKED_UP)
    + " ELSE false END "
    f"AND (g.meta->>'edit_id' IS NULL OR {_exists('ledger_edit', "g.meta->>'edit_id'")}) "
    f"AND (g.meta->>'txn_id' IS NULL OR {_exists('txn', "g.meta->>'txn_id'")})))"
)
# Filtering by action or target must not tell which of the hidden entries match.
_HOUSEHOLD_AUDIT_PAGE = text(
    f"SELECT g.id, g.at, g.actor, g.action, g.target_kind, g.target_id, g.meta, v.seen "  # noqa: S608  # nosec B608
    f"FROM audit_log g CROSS JOIN LATERAL (SELECT {_IN_SIGHT} AS seen OFFSET 0) v "
    "WHERE g.household_id = app_household() "
    "AND (CAST(:actor AS text) IS NULL OR g.actor = CAST(:actor AS text)) "
    "AND (CAST(:since AS timestamptz) IS NULL OR g.at >= CAST(:since AS timestamptz)) "
    "AND (CAST(:until AS timestamptz) IS NULL OR g.at < CAST(:until AS timestamptz)) "
    "AND (CAST(:before AS bigint) IS NULL OR g.id < CAST(:before AS bigint)) "
    "AND ((CAST(:action AS text) IS NULL AND CAST(:tk AS text) IS NULL) OR (v.seen "
    "AND (CAST(:action AS text) IS NULL OR g.action = CAST(:action AS text)) "
    "AND (CAST(:tk AS text) IS NULL OR g.target_kind = CAST(:tk AS text)))) "
    "ORDER BY g.id DESC LIMIT :limit"
)
# The names come from rows this person may read, so a hidden one stays without a name.
_ACTIVITY = text(
    "SELECT g.id, g.at, g.action, who.display_name AS by, CASE g.target_kind "  # noqa: S608  # nosec B608
    "WHEN 'membership' THEN (SELECT p.display_name FROM person p WHERE p.user_id::text = "
    "g.target_id AND p.household_id = g.household_id) "
    "WHEN 'person' THEN (SELECT p.display_name FROM person p WHERE p.id::text = g.target_id) "
    "WHEN 'household_invitation' THEN (SELECT i.display_name FROM household_invitation i "
    "WHERE i.id::text = g.target_id AND i.household_id = g.household_id) "
    "WHEN 'account' THEN (SELECT COALESCE(a.nickname, a.name) FROM account a "
    "WHERE a.id::text = g.target_id) "
    "WHEN 'connection' THEN (SELECT c.display_name FROM connection c "
    "WHERE c.id::text = g.target_id) "
    "WHEN 'budget' THEN (SELECT b.name FROM budget b WHERE b.id::text = g.target_id) "
    "END AS subject FROM audit_log g LEFT JOIN person who "
    "ON who.household_id = g.household_id AND g.actor = 'user:' || who.user_id::text "
    "WHERE g.household_id = app_household() AND g.action = ANY (:actions) "
    "AND (CAST(:before AS bigint) IS NULL OR g.id < CAST(:before AS bigint)) "
    f"AND {_IN_SIGHT} ORDER BY g.id DESC LIMIT :limit"
)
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
        # One static statement: an unset filter is a NULL parameter, so no SQL is built at runtime.
        params: dict[str, Any] = {
            "status": flt.status, "queue": flt.queue, "task": flt.task,
            "before": flt.before_id, "limit": flt.limit + 1,
        }  # fmt: skip
        rows = (await s.execute(_JOBS, params)).all()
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
        """The system's own chain, for operators."""
        rows, before = await self._rows(_AUDIT_PAGE, flt)
        return AuditPage([_audit_row(r) for r in rows], before)

    async def household_page(self, flt: AuditFilter) -> AuditPage:
        """A household's chain, as the signed-in person may read it."""
        rows, before = await self._rows(_HOUSEHOLD_AUDIT_PAGE, flt)
        return AuditPage(
            [
                _audit_row(r)
                if r.seen
                else AuditRowView(r.id, r.at, r.actor, "", None, None, {}, hidden=True)
                for r in rows
            ],
            before,
        )

    async def activity(
        self, actions: Sequence[str], *, before: int | None, limit: int
    ) -> ActivityPage:
        """What people did, newest first, as far as the signed-in person may know of it."""
        params = {"actions": list(actions), "before": before, "limit": limit + 1}
        rows = (await self._s.execute(_ACTIVITY, params)).all()
        return ActivityPage(
            [ActivityEntry(r.id, r.at, r.by, r.action, r.subject) for r in rows[:limit]],
            rows[limit - 1].id if len(rows) > limit else None,
        )

    async def _rows(self, query: TextClause, flt: AuditFilter) -> tuple[Sequence[Any], int | None]:
        params: dict[str, Any] = {
            "action": flt.action, "actor": flt.actor, "tk": flt.target_kind,
            "since": flt.since, "until": flt.until, "before": flt.before_id,
            "limit": flt.limit + 1,
        }  # fmt: skip
        rows = (await self._s.execute(query, params)).all()
        more = len(rows) > flt.limit
        rows = rows[: flt.limit]
        return rows, rows[-1].id if more and rows else None


def _audit_row(r: Any) -> AuditRowView:
    return AuditRowView(
        r.id, r.at, r.actor, r.action, r.target_kind, r.target_id, display_meta(r.meta or {})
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
