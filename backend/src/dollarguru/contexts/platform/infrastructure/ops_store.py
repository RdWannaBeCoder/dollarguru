"""SQL for ops records, backup manifests and restore-drill checks (docs/specs/M0.6.md §4.5 to 4.8).

dg_backup sessions start read-only (roles.sql). The ops CLI writes run records through a separate
engine that opts out with `default_transaction_read_only=off` at connect time.

Run records (`ops_run`) are written by the ops container as dg_backup (backup, drill, deploy) and
by the worker as dg_app (catch-up only; RLS holds it to that). Whole-database reads (row counts,
audit chains) need dg_backup, the role that bypasses RLS; they set `row_security = off` so a
missing bypass fails loudly instead of silently counting one household.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.domain.audit import ChainRow, check_chain
from dollarguru.contexts.platform.domain.ops import (
    SYSTEM_CHAIN,
    DrillProblem,
    OpsKind,
    OpsStatus,
    detail_json,
)

_TABLES = text(
    "SELECT c.relname FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace "
    "AND c.relkind IN ('r', 'p') ORDER BY c.relname"
)


@dataclass(frozen=True, slots=True)
class OpsRun:
    id: uuid.UUID
    kind: str
    status: str
    started_at: datetime
    finished_at: datetime | None
    host: str
    detail: Mapping[str, object]


async def start_run(
    session: AsyncSession, kind: OpsKind, host: str, detail: Mapping[str, object]
) -> uuid.UUID:
    result = await session.execute(
        text(
            "INSERT INTO ops_run (kind, status, host, detail) "
            "VALUES (:kind, 'running', :host, CAST(:detail AS jsonb)) RETURNING id"
        ),
        {"kind": kind, "host": host, "detail": detail_json(detail)},
    )
    return result.scalar_one()


async def finish_run(
    session: AsyncSession, run_id: uuid.UUID, status: OpsStatus, detail: Mapping[str, object]
) -> None:
    if status == "running":
        raise ValueError("finish a run as ok or failed")
    await session.execute(
        text(
            "UPDATE ops_run SET status = :status, finished_at = greatest(now(), started_at), "
            "detail = detail || CAST(:detail AS jsonb) WHERE id = :id"
        ),
        {"status": status, "detail": detail_json(detail), "id": run_id},
    )


async def record_finished(
    session: AsyncSession,
    kind: OpsKind,
    status: OpsStatus,
    host: str,
    detail: Mapping[str, object],
) -> uuid.UUID:
    """A run recorded in one step (catch-up by the worker, a drill result after teardown)."""
    result = await session.execute(
        text(
            "INSERT INTO ops_run (kind, status, host, detail, finished_at) "
            "VALUES (:kind, :status, :host, CAST(:detail AS jsonb), now()) RETURNING id"
        ),
        {"kind": kind, "status": status, "host": host, "detail": detail_json(detail)},
    )
    return result.scalar_one()


async def last_runs(session: AsyncSession) -> list[OpsRun]:
    """The newest run of each kind."""
    rows = (
        await session.execute(
            text(
                "SELECT DISTINCT ON (kind) id, kind, status, started_at, finished_at, host, detail "
                "FROM ops_run ORDER BY kind, started_at DESC"
            )
        )
    ).all()
    return [OpsRun(*r) for r in rows]


async def last_ok(session: AsyncSession, kind: OpsKind, since: datetime) -> bool:
    result = await session.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM ops_run WHERE kind = :kind AND status = 'ok' "
            "AND started_at >= :since)"
        ),
        {"kind": kind, "since": since},
    )
    return bool(result.scalar_one())


# ------------------------------------------------------------- whole-database reads (dg_backup)


async def _no_rls(session: AsyncSession) -> None:
    await session.execute(text("SET LOCAL row_security = off"))


async def table_counts(session: AsyncSession) -> dict[str, int]:
    await _no_rls(session)
    names = [r[0] for r in (await session.execute(_TABLES)).all()]
    counts: dict[str, int] = {}
    for name in names:
        # Table names come from pg_class, quoted as identifiers.
        quoted = '"' + name.replace('"', '""') + '"'
        sql = f"SELECT count(*) FROM {quoted}"  # noqa: S608  # nosec B608 - quoted identifier
        counts[name] = int((await session.execute(text(sql))).scalar_one())
    return counts


async def schema_revision(session: AsyncSession) -> str:
    return str(
        (await session.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
    )


async def server_version(session: AsyncSession) -> str:
    return str((await session.execute(text("SHOW server_version"))).scalar_one())


def _chain_key(household_id: uuid.UUID | None) -> str:
    return SYSTEM_CHAIN if household_id is None else str(household_id)


async def audit_heads(session: AsyncSession) -> dict[str, str]:
    await _no_rls(session)
    rows = (
        await session.execute(
            text(
                "SELECT DISTINCT ON (household_id) household_id, row_hash FROM audit_log "
                "ORDER BY household_id, id DESC"
            )
        )
    ).all()
    return {_chain_key(r[0]): str(r[1]) for r in rows}


async def audit_chain_problems(session: AsyncSession) -> list[DrillProblem]:
    """Recompute every household's chain (and the system chain) from the stored rows."""
    await _no_rls(session)
    rows = (
        await session.execute(
            text(
                "SELECT a.household_id, a.id, a.prev_hash, a.row_hash, audit_row_hash(a) "
                "FROM audit_log a ORDER BY a.household_id, a.id"
            )
        )
    ).all()
    chains: dict[str, list[ChainRow]] = defaultdict(list)
    for hh, rid, prev, row_hash, recomputed in rows:
        chains[_chain_key(hh)].append(ChainRow(rid, prev, row_hash, recomputed))
    problems: list[DrillProblem] = []
    for key, chain in sorted(chains.items()):
        check = check_chain(chain)
        if not check.ok:
            problems.append(
                DrillProblem(
                    "audit_chain", f"chain {key}: row {check.first_bad_id}: {check.reason}"
                )
            )
    return problems


async def rls_catalogue_problems(session: AsyncSession) -> list[DrillProblem]:
    """Every table with a household_id column must have RLS enabled and forced."""
    rows = (
        await session.execute(
            text(
                "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c "
                "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'household_id' "
                "AND NOT a.attisdropped WHERE c.relnamespace = 'public'::regnamespace "
                "AND c.relkind = 'r' ORDER BY c.relname"
            )
        )
    ).all()
    return [
        DrillProblem("rls_catalogue", f"{name}: row-level security is not enabled and forced")
        for name, enabled, forced in rows
        if not (enabled and forced)
    ]


async def inv01_problems(session: AsyncSession) -> list[DrillProblem]:
    """INV-01: the splits of the current version sum exactly to the transaction amount.

    Older versions keep the amounts of their day: a provider may correct an amount later."""
    await _no_rls(session)
    rows = (
        await session.execute(
            text(
                "SELECT s.txn_id, s.version FROM txn_split s JOIN txn t ON t.id = s.txn_id "
                "WHERE s.version = (SELECT max(a.version) FROM txn_annotation a "
                "WHERE a.txn_id = s.txn_id) GROUP BY s.txn_id, s.version, t.amount_minor "
                "HAVING sum(s.amount_minor) <> t.amount_minor LIMIT 5"
            )
        )
    ).all()
    return [DrillProblem("inv01", f"txn {r[0]} version {r[1]}: splits do not sum") for r in rows]


async def household_row_counts(session: AsyncSession, table: str) -> dict[uuid.UUID | None, int]:
    """Rows per household in one household table (dg_backup), for the isolation probe."""
    await _no_rls(session)
    quoted = '"' + table.replace('"', '""') + '"'
    sql = f"SELECT household_id, count(*) FROM {quoted} GROUP BY household_id"  # noqa: S608  # nosec B608 - quoted identifier
    rows = (await session.execute(text(sql))).all()
    return {r[0]: int(r[1]) for r in rows}


async def visible_rows(session: AsyncSession, table: str) -> int:
    """Rows of `table` this (dg_app, household-scoped) session can see."""
    quoted = '"' + table.replace('"', '""') + '"'
    sql = f"SELECT count(*) FROM {quoted}"  # noqa: S608  # nosec B608 - quoted identifier
    return int((await session.execute(text(sql))).scalar_one())


async def reference_problems(session: AsyncSession) -> list[DrillProblem]:
    problems: list[DrillProblem] = []
    checks = (
        ("currency", "SELECT count(*) FROM currency"),
        ("category", "SELECT count(*) FROM category WHERE household_id IS NULL"),
    )
    for table, sql in checks:
        n = int((await session.execute(text(sql))).scalar_one())
        if n == 0:
            problems.append(DrillProblem("reference_data", f"no {table} reference rows"))
    return problems
