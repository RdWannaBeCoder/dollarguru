"""Audit hash chain (NFR-006, spec §4.4)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator

import psycopg
import pytest
from psycopg import errors
from sqlalchemy import text

from dollarguru.contexts.platform.application import audit
from dollarguru.contexts.platform.domain.audit import AuditEntry, ChainCheck
from dollarguru.contexts.platform.infrastructure.audit_store import SqlAuditStore
from dollarguru.core.ids import HouseholdId
from dollarguru.db.engine import SessionFactory, make_engine, make_session_factory
from dollarguru.db.session import household_scope, system_scope
from support.db import Households, Urls, new_household

pytestmark = pytest.mark.anyio


@pytest.fixture
async def sessions(urls: Urls, households: Households) -> AsyncIterator[SessionFactory]:
    del households  # currencies and categories must exist before new households
    engine = make_engine(urls.app, pool_size=10)
    yield make_session_factory(engine)
    await engine.dispose()


async def _record(factory: SessionFactory, hh: uuid.UUID, n: int) -> None:
    async with household_scope(factory, HouseholdId(hh)) as session:
        await audit.record(
            SqlAuditStore(session),
            AuditEntry(
                actor="user:test",
                action="txn.annotate",
                target_kind="txn",
                target_id=str(n),
                meta={"n": n},
            ),
        )


async def _verify(factory: SessionFactory, hh: uuid.UUID) -> ChainCheck:
    async with household_scope(factory, HouseholdId(hh)) as session:
        return await audit.verify(SqlAuditStore(session))


async def test_concurrent_writers_build_one_unbroken_chain(
    urls: Urls, sessions: SessionFactory
) -> None:
    hh = new_household(urls.admin)
    await asyncio.gather(*(_record(sessions, hh, n) for n in range(40)))
    check = await _verify(sessions, hh)
    assert check.ok, check
    assert check.rows_checked == 40


async def test_each_household_has_its_own_chain(urls: Urls, sessions: SessionFactory) -> None:
    h1, h2 = new_household(urls.admin), new_household(urls.admin)
    for n in range(3):
        await _record(sessions, h1, n)
        await _record(sessions, h2, n)
    async with household_scope(sessions, HouseholdId(h1)) as session:
        first = (
            await session.execute(text("SELECT prev_hash FROM audit_log ORDER BY id LIMIT 1"))
        ).scalar_one()
    assert first is None  # a household's chain starts at its own first row
    assert (await _verify(sessions, h1)).rows_checked == 3


async def test_system_chain_in_system_scope(sessions: SessionFactory) -> None:
    async with system_scope(sessions) as session:
        await audit.record(SqlAuditStore(session), AuditEntry(actor="system:test", action="boot"))
    async with system_scope(sessions) as session:
        assert (await audit.verify(SqlAuditStore(session))).ok


async def test_tampering_is_detected(urls: Urls, sessions: SessionFactory) -> None:
    hh = new_household(urls.admin)
    for n in range(5):
        await _record(sessions, hh, n)
    with psycopg.connect(urls.admin) as conn:
        victim = conn.execute(
            "SELECT id FROM audit_log WHERE household_id = %s ORDER BY id OFFSET 2 LIMIT 1", (hh,)
        ).fetchone()
        assert victim is not None
        conn.execute("ALTER TABLE audit_log DISABLE TRIGGER audit_log_guard")
        conn.execute("UPDATE audit_log SET meta = '{\"n\": 99}' WHERE id = %s", (victim[0],))
        conn.execute("ALTER TABLE audit_log ENABLE TRIGGER audit_log_guard")
    check = await _verify(sessions, hh)
    assert not check.ok
    assert check.first_bad_id == victim[0]
    assert check.reason is not None
    assert "content" in check.reason


async def test_the_app_cannot_choose_the_hash(urls: Urls, sessions: SessionFactory) -> None:
    hh = new_household(urls.admin)
    async with household_scope(sessions, HouseholdId(hh)) as session:
        await session.execute(
            text(
                "INSERT INTO audit_log (household_id, actor, action, prev_hash, row_hash) "
                "VALUES (app_household(), 'user:x', 'forge', 'fake', 'fake')"
            )
        )
    assert (await _verify(sessions, hh)).ok


def test_repeatable_read_writes_are_refused(urls: Urls, households: Households) -> None:
    del households
    hh = new_household(urls.admin)
    with psycopg.connect(urls.app) as conn:
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        with pytest.raises(errors.RaiseException, match="READ COMMITTED"), conn.transaction():
            conn.execute("SELECT set_config('app.household_id', %s, true)", (str(hh),))
            conn.execute(
                "INSERT INTO audit_log (household_id, actor, action, row_hash) "
                "VALUES (app_household(), 'user:x', 'y', '')"
            )
