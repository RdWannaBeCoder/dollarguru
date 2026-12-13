"""Transactional outbox and dispatcher (ADR-005, spec §4.6)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.application.outbox import ConsumerRegistry
from dollarguru.contexts.platform.domain.outbox import OutboxEvent
from dollarguru.contexts.platform.infrastructure.dispatcher import Dispatcher
from dollarguru.core.ids import HouseholdId
from dollarguru.db.engine import SessionFactory, make_engine, make_session_factory
from dollarguru.db.outbox import emit
from dollarguru.db.session import household_scope, system_scope
from support.db import Households, Urls, new_household

pytestmark = pytest.mark.anyio


@dataclass
class Env:
    app: SessionFactory
    dispatcher: SessionFactory
    urls: Urls
    calls: list[tuple[str, int, uuid.UUID | None]] = field(default_factory=list)

    def make(self, registry: ConsumerRegistry, **kw: int) -> Dispatcher:
        return Dispatcher(
            app_sessions=self.app, dispatcher_sessions=self.dispatcher, registry=registry, **kw
        )


@pytest.fixture
async def env(urls: Urls, households: Households) -> AsyncIterator[Env]:
    del households  # currencies must exist before new households
    app_engine = make_engine(urls.app)
    d_engine = make_engine(urls.dispatcher)
    yield Env(make_session_factory(app_engine), make_session_factory(d_engine), urls)
    await app_engine.dispose()
    await d_engine.dispose()


def _type() -> str:
    return f"test.{uuid.uuid4().hex[:8]}"  # unique per test, so other tests' events are ignored


async def _emit(
    env: Env, hh: uuid.UUID | None, event_type: str, payload: dict[str, object] | None = None
) -> int:
    scope = system_scope(env.app) if hh is None else household_scope(env.app, HouseholdId(hh))
    async with scope as session:
        return await emit(
            session, aggregate="test", aggregate_id=None, type=event_type, payload=payload or {}
        )


def _delivery(env: Env, event_id: int) -> dict[str, tuple[object, ...]]:
    with psycopg.connect(env.urls.admin) as conn:
        rows = conn.execute(
            "SELECT consumer, delivered_at, attempts, last_error, dead_at FROM outbox_delivery "
            "WHERE event_id = %s",
            (event_id,),
        ).fetchall()
        processed = conn.execute(
            "SELECT processed_at FROM outbox_event WHERE id = %s", (event_id,)
        ).fetchone()
    out: dict[str, tuple[object, ...]] = {r[0]: r[1:] for r in rows}
    out["__processed__"] = (processed[0] if processed else None,)
    return out


def _make_due(env: Env, event_id: int) -> None:
    with psycopg.connect(env.urls.admin) as conn:
        conn.execute(
            "UPDATE outbox_delivery SET next_attempt_at = now() - interval '1 second' "
            "WHERE event_id = %s",
            (event_id,),
        )


async def test_emit_rolls_back_with_the_transaction(env: Env) -> None:
    hh = new_household(env.urls.admin)
    event_type = _type()
    with pytest.raises(RuntimeError):
        async with household_scope(env.app, HouseholdId(hh)) as session:
            await emit(session, aggregate="test", aggregate_id=None, type=event_type, payload={})
            raise RuntimeError("the data change failed")
    with psycopg.connect(env.urls.admin) as conn:
        assert conn.execute(
            "SELECT count(*) FROM outbox_event WHERE type = %s", (event_type,)
        ).fetchone() == (0,)


async def test_event_is_filed_under_the_scope_household(env: Env) -> None:
    hh = new_household(env.urls.admin)
    event_id = await _emit(env, hh, _type(), {"amount": "12.30"})
    with psycopg.connect(env.urls.admin) as conn:
        row = conn.execute(
            "SELECT household_id, payload FROM outbox_event WHERE id = %s", (event_id,)
        ).fetchone()
    assert row == (hh, {"amount": "12.30"})


async def test_every_consumer_runs_once_in_the_event_household(env: Env) -> None:
    hh = new_household(env.urls.admin)
    event_type = _type()
    registry = ConsumerRegistry()

    async def first(session: AsyncSession, event: OutboxEvent) -> None:
        seen = (await session.execute(text("SELECT app_household()"))).scalar_one()
        env.calls.append(("first", event.id, seen))

    async def second(session: AsyncSession, event: OutboxEvent) -> None:
        env.calls.append(("second", event.id, event.household_id))

    registry.register(event_type, "first", first)
    registry.register(event_type, "second", second)
    event_id = await _emit(env, hh, event_type)
    dispatcher = env.make(registry)
    await dispatcher.run_once()
    await dispatcher.run_once()  # redelivery attempt: nothing runs twice
    assert sorted(env.calls) == [("first", event_id, hh), ("second", event_id, hh)]
    state = _delivery(env, event_id)
    assert state["__processed__"][0] is not None
    assert state["first"][0] is not None
    assert state["second"][0] is not None


async def test_failing_consumer_is_retried_without_blocking_others(env: Env) -> None:
    hh = new_household(env.urls.admin)
    event_type = _type()
    registry = ConsumerRegistry()
    attempts = {"n": 0}

    async def flaky(session: AsyncSession, event: OutboxEvent) -> None:
        # Writes, then crashes: the write must roll back with the delivery mark.
        await session.execute(
            text(
                "INSERT INTO audit_log (household_id, actor, action, row_hash) "
                "VALUES (app_household(), 'system:flaky', 'x', '')"
            )
        )
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise ValueError("secret account 12345 must not be stored")

    async def steady(session: AsyncSession, event: OutboxEvent) -> None:
        env.calls.append(("steady", event.id, event.household_id))

    registry.register(event_type, "flaky", flaky)
    registry.register(event_type, "steady", steady)
    event_id = await _emit(env, hh, event_type)
    dispatcher = env.make(registry)

    await dispatcher.run_once()
    state = _delivery(env, event_id)
    assert state["steady"][0] is not None
    delivered_at, tries, last_error, dead_at = state["flaky"]
    assert (delivered_at, tries, last_error, dead_at) == (None, 1, "ValueError", None)
    assert state["__processed__"] == (None,)
    with psycopg.connect(env.urls.admin) as conn:
        assert conn.execute(
            "SELECT count(*) FROM audit_log WHERE household_id = %s", (hh,)
        ).fetchone() == (0,)

    await dispatcher.run_once()  # backoff not elapsed: nothing happens
    assert attempts["n"] == 1
    _make_due(env, event_id)
    await dispatcher.run_once()
    state = _delivery(env, event_id)
    assert state["flaky"][0] is not None
    assert state["__processed__"][0] is not None
    assert env.calls == [("steady", event_id, hh)]
    with psycopg.connect(env.urls.admin) as conn:
        assert conn.execute(
            "SELECT count(*) FROM audit_log WHERE household_id = %s", (hh,)
        ).fetchone() == (1,)


async def test_consumer_is_dead_after_max_attempts(env: Env) -> None:
    hh = new_household(env.urls.admin)
    event_type = _type()
    registry = ConsumerRegistry()

    async def broken(session: AsyncSession, event: OutboxEvent) -> None:
        raise KeyError("always")

    registry.register(event_type, "broken", broken)
    event_id = await _emit(env, hh, event_type)
    dispatcher = env.make(registry, max_attempts=2)
    await dispatcher.run_once()
    _make_due(env, event_id)
    await dispatcher.run_once()
    state = _delivery(env, event_id)
    assert state["broken"][1] == 2
    assert state["broken"][3] is not None
    assert state["__processed__"][0] is not None


async def test_two_dispatchers_never_deliver_the_same_event_twice(env: Env) -> None:
    hh = new_household(env.urls.admin)
    event_type = _type()
    registry = ConsumerRegistry()

    async def slow(session: AsyncSession, event: OutboxEvent) -> None:
        await asyncio.sleep(0.01)
        env.calls.append(("slow", event.id, event.household_id))

    registry.register(event_type, "slow", slow)
    ids = [await _emit(env, hh, event_type) for _ in range(20)]
    d1, d2 = env.make(registry, batch_size=5), env.make(registry, batch_size=5)
    for _ in range(6):
        await asyncio.gather(d1.run_once(), d2.run_once())
    assert sorted(c[1] for c in env.calls) == sorted(ids)


async def test_system_events_run_in_system_scope(env: Env) -> None:
    event_type = _type()
    registry = ConsumerRegistry()

    async def handler(session: AsyncSession, event: OutboxEvent) -> None:
        seen = (await session.execute(text("SELECT app_household()"))).scalar_one()
        env.calls.append(("system", event.id, seen))

    registry.register(event_type, "system", handler)
    event_id = await _emit(env, None, event_type)
    await env.make(registry).run_once()
    assert env.calls == [("system", event_id, None)]


async def test_events_without_consumers_are_marked_processed(env: Env) -> None:
    hh = new_household(env.urls.admin)
    event_id = await _emit(env, hh, _type())
    await env.make(ConsumerRegistry()).run_once()
    assert _delivery(env, event_id)["__processed__"][0] is not None


async def test_run_forever_wakes_on_notify_and_stops(env: Env) -> None:
    hh = new_household(env.urls.admin)
    event_type = _type()
    registry = ConsumerRegistry()
    done = asyncio.Event()

    async def handler(session: AsyncSession, event: OutboxEvent) -> None:
        done.set()

    registry.register(event_type, "notify", handler)
    stop = asyncio.Event()
    task = asyncio.create_task(
        env.make(registry).run_forever(env.urls.dispatcher, poll_seconds=30, stop=stop)
    )
    await asyncio.sleep(0.3)  # the loop is now waiting on LISTEN with a long poll interval
    await _emit(env, hh, event_type)
    await asyncio.wait_for(done.wait(), timeout=5)
    stop.set()
    await _emit(env, hh, _type())  # wakes the loop so it sees `stop`
    await asyncio.wait_for(task, timeout=5)


def test_registry_refuses_duplicate_names() -> None:
    registry = ConsumerRegistry()

    @registry.consumer("a", name="x")
    async def handler(session: AsyncSession, event: OutboxEvent) -> None:
        return None

    with pytest.raises(ValueError, match="already registered"):
        registry.register("b", "x", handler)
    assert [c.name for c in registry.for_type("a")] == ["x"]
