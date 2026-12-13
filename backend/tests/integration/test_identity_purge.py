"""`worker purge-auth` deletes only expired challenges and idempotency keys (M0.4 §5).

M0.5 schedules the same purge hourly as the Procrastinate task `identity:purge_auth`.
"""

from __future__ import annotations

from datetime import UTC, datetime

import psycopg
import pytest

from dollarguru.contexts.platform.infrastructure.jobs import (
    WorkerResources,
    build_app,
    configure,
)
from dollarguru.core.clock import FixedClock
from dollarguru.db.engine import make_engine, make_session_factory
from dollarguru.entrypoints import worker
from support.db import Urls, one


def _seed_one_expired_one_live(urls: Urls) -> None:
    with psycopg.connect(urls.admin, autocommit=True) as conn:
        conn.execute("DELETE FROM auth_challenge")
        conn.execute(
            "INSERT INTO auth_challenge (id, purpose, challenge_hash, created_at, expires_at) "
            "VALUES (gen_random_uuid(), 'apple_sign_in', sha256('one'), "
            "        now() - interval '2 hours', now() - interval '1 hour'), "
            "       (gen_random_uuid(), 'apple_sign_in', sha256('two'), "
            "        now(), now() + interval '5 minutes')"
        )


def test_purge_removes_only_expired_rows(urls: Urls, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_one_expired_one_live(urls)
    monkeypatch.setenv("DG_DATABASE_URL", urls.app)
    monkeypatch.setenv("DG_DATABASE_URL_AUTH", urls.auth)
    assert worker.main(["purge-auth"]) == 0
    with psycopg.connect(urls.admin) as conn:
        assert one(conn, "SELECT count(*) FROM auth_challenge") == 1
        assert (
            one(conn, "SELECT count(*) FROM auth_challenge WHERE challenge_hash = sha256('two')")
            == 1
        )


def test_purge_needs_the_auth_url(monkeypatch: pytest.MonkeyPatch, urls: Urls) -> None:
    monkeypatch.setenv("DG_DATABASE_URL", urls.app)
    monkeypatch.delenv("DG_DATABASE_URL_AUTH", raising=False)
    with pytest.raises(RuntimeError, match="DG_DATABASE_URL_AUTH"):
        worker.main(["purge-auth"])


def test_purge_is_scheduled_hourly_on_the_worker() -> None:
    app = build_app("postgresql://unused@127.0.0.1/unused", worker.BLUEPRINTS)
    task = app.tasks[f"identity:{worker.PURGE_AUTH_TASK}"]
    assert task.queueing_lock == worker.PURGE_AUTH_TASK
    periodic = [p for p in app.periodic_registry.periodic_tasks.values() if p.task is task]
    assert [p.cron for p in periodic] == [worker.PURGE_AUTH_CRON]


@pytest.mark.anyio
async def test_scheduled_purge_job_removes_expired_rows(urls: Urls) -> None:
    _seed_one_expired_one_live(urls)
    app_engine = make_engine(urls.app, pool_size=1)
    auth_engine = make_engine(urls.auth, pool_size=1)
    sessions = make_session_factory(app_engine)
    configure(WorkerResources(sessions, sessions, FixedClock(datetime.now(UTC))))
    worker.configure_auth(make_session_factory(auth_engine))
    try:
        await worker.purge_auth(0)
    finally:
        configure(None)
        worker.configure_auth(None)
        await app_engine.dispose()
        await auth_engine.dispose()
    with psycopg.connect(urls.admin) as conn:
        assert one(conn, "SELECT count(*) FROM auth_challenge") == 1


@pytest.mark.anyio
async def test_scheduled_purge_needs_auth_sessions() -> None:
    with pytest.raises(RuntimeError, match="auth sessions"):
        await worker.purge_auth(0)
