"""M0.6 ops: dg_backup, ops_run, drill checks, scheduler catch-up and the stack heartbeat."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import procrastinate
import psycopg
import pytest
from alembic import command
from psycopg import errors

from dollarguru.contexts.platform.domain.ops import BackupManifest
from dollarguru.contexts.platform.infrastructure import ops_store
from dollarguru.contexts.platform.infrastructure.catch_up import CatchUpLoop
from dollarguru.contexts.platform.infrastructure.heartbeat import StackHeartbeat
from dollarguru.contexts.platform.infrastructure.jobs import build_app
from dollarguru.core.clock import FixedClock
from dollarguru.core.secrets import SecretValue
from dollarguru.db.engine import SessionFactory, make_engine, make_session_factory
from dollarguru.db.session import system_scope
from dollarguru.entrypoints import worker
from dollarguru.entrypoints.ops import build_manifest, drill_problems
from support.db import Households, Urls, alembic_config, one

pytestmark = pytest.mark.anyio
ROOT = Path(__file__).resolve().parents[3]


@dataclass
class Sessions:
    backup: SessionFactory
    backup_rw: SessionFactory
    app: SessionFactory


@pytest.fixture
async def sessions(urls: Urls) -> AsyncIterator[Sessions]:
    ro = make_engine(urls.backup, pool_size=1)
    rw = make_engine(urls.backup, pool_size=1, settings={"default_transaction_read_only": "off"})
    app = make_engine(urls.app, pool_size=1)
    yield Sessions(make_session_factory(ro), make_session_factory(rw), make_session_factory(app))
    for e in (ro, rw, app):
        await e.dispose()


@dataclass
class DrillDb:
    """A database of its own for the drill checks, which look at every chain and table: the
    shared test database holds rows other tests deliberately damage (audit tampering)."""

    urls: Urls
    households: Households
    sessions: Sessions


@pytest.fixture(scope="module")
async def drill_db(
    fresh_db_factory: Callable[[], Urls], household_loader: Callable[[Urls], Households]
) -> AsyncIterator[DrillDb]:
    urls = fresh_db_factory()
    command.upgrade(alembic_config(urls.owner), "head")
    households = await asyncio.to_thread(household_loader, urls)
    ro = make_engine(urls.backup, pool_size=1)
    rw = make_engine(urls.backup, pool_size=1, settings={"default_transaction_read_only": "off"})
    app = make_engine(urls.app, pool_size=1)
    yield DrillDb(
        urls,
        households,
        Sessions(make_session_factory(ro), make_session_factory(rw), make_session_factory(app)),
    )
    for e in (ro, rw, app):
        await e.dispose()


# ------------------------------------------------------------------------- dg_backup


def test_backup_role_reads_every_household_with_row_security_off(
    urls: Urls, households: Households
) -> None:
    # pg_dump turns row_security off and errors if a policy would hide rows.
    with psycopg.connect(urls.backup) as conn:
        conn.execute("SET row_security = off")
        # Other tests may add households to this shared database; both Riveras must be seen.
        n = one(
            conn,
            "SELECT count(DISTINCT household_id) FROM txn WHERE household_id IN (%s, %s)",
            (households.a, households.b),
        )
    assert n == 2
    with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.owner) as conn:
        conn.execute("SET row_security = off")
        conn.execute("SELECT count(*) FROM txn")


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE txn SET amount_minor = amount_minor",
        "DELETE FROM person",
        "INSERT INTO currency (code, minor_units, name) VALUES ('XTS', 2, 'Test')",
        "CREATE TABLE sneaky (id int)",
        "DELETE FROM ops_run",
        "UPDATE ops_run SET kind = 'deploy'",
    ],
)
def test_backup_role_writes_nothing_else(urls: Urls, households: Households, sql: str) -> None:
    del households
    opts = "-c default_transaction_read_only=off"
    with (
        pytest.raises((errors.InsufficientPrivilege, errors.ReadOnlySqlTransaction)),
        psycopg.connect(urls.backup, options=opts) as conn,
    ):
        conn.execute(sql)  # type: ignore[arg-type]


def test_backup_sessions_start_read_only(urls: Urls) -> None:
    with pytest.raises(errors.ReadOnlySqlTransaction), psycopg.connect(urls.backup) as conn:
        conn.execute("INSERT INTO ops_run (kind, status, host) VALUES ('backup', 'running', 'h')")


# ------------------------------------------------------------------------- ops_run


async def test_run_lifecycle_and_status(sessions: Sessions) -> None:
    async with system_scope(sessions.backup_rw) as s:
        rid = await ops_store.start_run(s, "backup", "test-host", {"tag": "nightly"})
    async with system_scope(sessions.backup_rw) as s:
        await ops_store.finish_run(s, rid, "ok", {"snapshot": "abc"})
    async with system_scope(sessions.app) as s:  # the worker (and M0.8's console) can read runs
        runs = {r.kind: r for r in await ops_store.last_runs(s)}
        assert await ops_store.last_ok(s, "backup", datetime.now(UTC) - timedelta(hours=1))
    run = runs["backup"]
    assert run.status == "ok"
    assert run.finished_at is not None
    assert run.detail == {"tag": "nightly", "snapshot": "abc"}
    with pytest.raises(ValueError, match="ok or failed"):
        async with system_scope(sessions.backup_rw) as s:
            await ops_store.finish_run(s, rid, "running", {})


async def test_the_worker_may_only_record_catch_up_runs(sessions: Sessions, urls: Urls) -> None:
    async with system_scope(sessions.app) as s:
        await ops_store.record_finished(s, "catch_up", "ok", "h", {"deferred": []})
    with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.app) as conn:
        conn.execute("INSERT INTO ops_run (kind, status, host) VALUES ('backup', 'ok', 'h')")
    with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.app) as conn:
        conn.execute("UPDATE ops_run SET status = 'failed'")


def test_ops_run_constraints(urls: Urls) -> None:
    opts = "-c default_transaction_read_only=off"
    for sql in (
        "INSERT INTO ops_run (kind, status, host) VALUES ('nope', 'running', 'h')",
        "INSERT INTO ops_run (kind, status, host, finished_at)"
        " VALUES ('backup', 'running', 'h', now())",
        "INSERT INTO ops_run (kind, status, host) VALUES ('backup', 'ok', 'h')",
        "INSERT INTO ops_run (kind, status, host, detail) VALUES ('backup', 'running', 'h', '[]')",
    ):
        with (
            pytest.raises(errors.CheckViolation),
            psycopg.connect(urls.backup, options=opts) as conn,
        ):
            conn.execute(sql)  # type: ignore[arg-type]


# ------------------------------------------------------------------------- drill checks


async def test_drill_checks_pass_on_an_intact_database(drill_db: DrillDb) -> None:
    sessions = drill_db.sessions
    manifest = await build_manifest(sessions.backup, "test-image")
    assert manifest.table_counts["txn"] > 0
    assert "system" in manifest.audit_heads
    assert len(manifest.audit_heads) >= 3  # the system chain and both households
    round_tripped = BackupManifest.from_json(manifest.to_json())
    assert await drill_problems(round_tripped, sessions.backup, sessions.app) == []


async def test_manifest_sql_matches_build_manifest(drill_db: DrillDb) -> None:
    """infra/postgres/manifest.sql (run by dg-dump in the dump's snapshot) and the Python
    definition must describe the database identically, or every drill would fail."""
    urls, sessions = drill_db.urls, drill_db.sessions
    sql = (ROOT / "infra" / "postgres" / "manifest.sql").read_text(encoding="utf-8")
    with psycopg.connect(urls.backup) as conn:
        conn.execute("SET row_security = off")
        row = conn.execute(sql.encode()).fetchone()
    assert row is not None
    raw = json.dumps(row[0])
    from_sql = BackupManifest.from_json(raw)
    from_python = await build_manifest(sessions.backup, "")
    assert from_sql.table_counts == from_python.table_counts
    assert from_sql.audit_heads == from_python.audit_heads
    assert from_sql.alembic_revision == from_python.alembic_revision
    assert from_sql.server_version == from_python.server_version


async def test_drill_checks_notice_a_missing_row(drill_db: DrillDb) -> None:
    urls, sessions, households = drill_db.urls, drill_db.sessions, drill_db.households
    manifest = await build_manifest(sessions.backup, "test-image")
    pid = uuid.uuid4()
    with psycopg.connect(urls.admin) as conn:
        conn.execute(
            "INSERT INTO person (id, household_id, display_name, relationship) "
            "VALUES (%s, %s, 'Extra', 'other')",
            (pid, households.a),
        )
    try:
        problems = await drill_problems(manifest, sessions.backup, sessions.app)
    finally:
        with psycopg.connect(urls.admin) as conn:
            conn.execute("DELETE FROM person WHERE id = %s", (pid,))
    # The insert also appends to M0.7's sync_change log, so two tables differ.
    assert {p.check for p in problems} == {"row_counts"}
    assert any(p.message.startswith("person:") for p in problems)


async def test_drill_checks_notice_a_broken_isolation_policy(drill_db: DrillDb) -> None:
    urls, sessions = drill_db.urls, drill_db.sessions
    manifest = await build_manifest(sessions.backup, "test-image")
    with psycopg.connect(urls.admin) as conn:
        conn.execute("ALTER TABLE account NO FORCE ROW LEVEL SECURITY")
        conn.execute("ALTER TABLE account DISABLE ROW LEVEL SECURITY")
    try:
        problems = await drill_problems(manifest, sessions.backup, sessions.app)
    finally:
        with psycopg.connect(urls.admin) as conn:
            conn.execute("ALTER TABLE account ENABLE ROW LEVEL SECURITY")
            conn.execute("ALTER TABLE account FORCE ROW LEVEL SECURITY")
    checks = {p.check for p in problems}
    assert {"rls_catalogue", "isolation"} <= checks


# ------------------------------------------------------------------------- catch-up


async def _queue_app(
    urls: Urls, cron: str
) -> tuple[procrastinate.App, procrastinate.App, list[int]]:
    """An app with the periodic task (for CatchUpLoop) and a worker app without it.

    A Procrastinate worker always starts its own periodic deferrer on the real clock, so a worker
    built from the periodic app also defers the current real slot when CI happens to run within
    ten minutes after it. The worker app registers the same task with no schedule.
    """
    ran: list[int] = []

    async def tick(timestamp: int = 0) -> None:
        ran.append(timestamp)

    bp = procrastinate.Blueprint()
    bp.periodic(cron=cron, periodic_id="test")(
        bp.task(name="tick", queue="catchup_test", queueing_lock="catchup_test_tick")(tick)
    )
    worker_bp = procrastinate.Blueprint()
    worker_bp.task(name="tick", queue="catchup_test", queueing_lock="catchup_test_tick")(tick)
    return (
        build_app(urls.queue, {"catchup": bp}),
        build_app(urls.queue, {"catchup": worker_bp}),
        ran,
    )


async def test_catch_up_defers_the_latest_missed_slot_once(
    urls: Urls, households: Households
) -> None:
    del households
    app, worker_app, ran = await _queue_app(urls, "7 * * * *")
    recorded: list[Mapping[str, object]] = []

    async def record(detail: Mapping[str, object]) -> None:
        recorded.append(detail)

    woke = datetime(2026, 12, 14, 13, 30, tzinfo=UTC)
    async with app.open_async(), worker_app.open_async():
        loop = CatchUpLoop(app, FixedClock(woke), record=record)
        first = await loop.tick()
        again = await loop.tick()  # same slot: nothing more
        # Another worker (or Procrastinate's own deferrer) racing for the slot: no duplicate.
        other = await CatchUpLoop(app, FixedClock(woke)).tick()
        await worker_app.run_worker_async(
            wait=False, install_signal_handlers=False, queues=["catchup_test"]
        )
        # Eight hours of "sleep" later: one run for the latest slot, the seven before are coalesced.
        later = CatchUpLoop(app, FixedClock(woke + timedelta(hours=8)), record=record)
        after_sleep = await later.tick()
        await worker_app.run_worker_async(
            wait=False, install_signal_handlers=False, queues=["catchup_test"]
        )
    slot = int(datetime(2026, 12, 14, 13, 7, tzinfo=UTC).timestamp())
    assert first == [{"task": "catchup:tick", "periodic_id": "test", "slot": slot}]
    assert again == []
    assert other == []
    assert after_sleep == [{"task": "catchup:tick", "periodic_id": "test", "slot": slot + 8 * 3600}]
    assert ran == [slot, slot + 8 * 3600]
    assert len(recorded) == 2


async def test_catch_up_skips_when_a_run_is_already_waiting(urls: Urls) -> None:
    app, worker_app, _ = await _queue_app(urls, "*/5 * * * *")
    t = datetime(2026, 12, 15, 9, 1, tzinfo=UTC)
    async with app.open_async(), worker_app.open_async():
        assert len(await CatchUpLoop(app, FixedClock(t)).tick()) == 1
        # Not run yet; a newer slot finds the queueing lock taken and defers nothing.
        assert await CatchUpLoop(app, FixedClock(t + timedelta(minutes=10))).tick() == []
        await worker_app.run_worker_async(
            wait=False, install_signal_handlers=False, queues=["catchup_test"]
        )


async def test_the_real_worker_tasks_have_catch_up_policies(urls: Urls) -> None:
    app = build_app(urls.queue, worker.BLUEPRINTS)
    # Procrastinate namespaces the shared module-level blueprints again every time a process
    # builds an app (the worker builds one); tests build several, so compare name endings.
    names = [p.task.name for p in app.periodic_registry.periodic_tasks.values()]
    for name in ("platform:fx_refresh_boc", "identity:purge_auth", "platform:heartbeat"):
        assert any(n.endswith(name) for n in names), name


# ------------------------------------------------------------------------- heartbeat


async def test_heartbeat_pings_only_when_healthy(sessions: Sessions) -> None:
    calls: list[str] = []
    ready = {"status": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/readyz":
            return httpx.Response(ready["status"])
        calls.append(str(request.url))
        assert request.content == b""
        return httpx.Response(200)

    beat = StackHeartbeat(
        SecretValue("https://hc.example/ping/abc"),
        api_ready_url="http://api:8000/readyz",
        sessions=sessions.app,
        transport=httpx.MockTransport(handler),
    )
    await beat()
    ready["status"] = 503
    await beat()
    assert calls == ["https://hc.example/ping/abc", "https://hc.example/ping/abc/fail"]


async def test_catch_up_recorder_writes_an_ops_run(sessions: Sessions) -> None:
    await worker.catch_up_recorder(sessions.app)({"deferred": [{"task": "t"}], "away_seconds": 9})
    async with system_scope(sessions.app) as s:
        runs = {r.kind: r for r in await ops_store.last_runs(s)}
    assert runs["catch_up"].detail["away_seconds"] == 9
