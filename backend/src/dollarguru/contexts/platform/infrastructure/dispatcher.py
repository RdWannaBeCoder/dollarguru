"""Outbox dispatcher (ADR-005, docs/specs/M0.3.md §4.6).

The dispatcher connects as `dg_dispatcher`, which may read every household's outbox through an
explicit policy (no BYPASSRLS). Each consumer runs as `dg_app` in its own transaction inside the
event's household scope, and writes its own `outbox_delivery` row in that transaction:

    claim events (FOR NO KEY UPDATE SKIP LOCKED)  ── dispatcher connection, held for the batch
      for each consumer not yet delivered:
        app transaction: mark delivered → run handler → commit   (or roll back both)
        on failure: dispatcher records attempts, next_attempt_at, dead_at
      all consumers delivered or dead → processed_at = now()

`FOR NO KEY UPDATE` (not `FOR UPDATE`) matters: the consumer's insert into outbox_delivery takes
a KEY SHARE lock on the event row through its foreign key, which FOR UPDATE would block.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.application.outbox import Consumer, ConsumerRegistry
from dollarguru.contexts.platform.domain.outbox import OutboxEvent, retry_delay_seconds
from dollarguru.db.engine import SessionFactory
from dollarguru.db.session import scope_for
from dollarguru.db.settings import libpq_url

log = logging.getLogger(__name__)

CHANNEL = "outbox_event"

_CLAIM = text(
    "SELECT id, household_id, aggregate, aggregate_id, type, payload, created_at, now() AS db_now "
    "FROM outbox_event WHERE processed_at IS NULL ORDER BY id LIMIT :limit "
    "FOR NO KEY UPDATE SKIP LOCKED"
)
_STATES = text(
    "SELECT consumer, delivered_at, attempts, next_attempt_at, dead_at "
    "FROM outbox_delivery WHERE event_id = :event_id"
)
_MARK_DELIVERED = text(
    "INSERT INTO outbox_delivery (event_id, consumer, household_id, delivered_at) "
    "VALUES (:event_id, :consumer, app_household(), now()) "
    "ON CONFLICT (event_id, consumer) DO UPDATE SET delivered_at = now() "
    "WHERE outbox_delivery.delivered_at IS NULL RETURNING 1"
)
_RECORD_FAILURE = text(
    "INSERT INTO outbox_delivery (event_id, consumer, household_id, attempts, last_error, "
    "next_attempt_at, dead_at) VALUES (:event_id, :consumer, :household_id, :attempts, :error, "
    "now() + make_interval(secs => :delay), CASE WHEN :dead THEN now() END) "
    "ON CONFLICT (event_id, consumer) DO UPDATE SET attempts = EXCLUDED.attempts, "
    "last_error = EXCLUDED.last_error, next_attempt_at = EXCLUDED.next_attempt_at, "
    "dead_at = EXCLUDED.dead_at"
)
_PROCESSED = text("UPDATE outbox_event SET processed_at = now() WHERE id = :event_id")


@dataclass(frozen=True, slots=True)
class _State:
    delivered_at: datetime | None
    attempts: int
    next_attempt_at: datetime | None
    dead_at: datetime | None


class Dispatcher:
    def __init__(
        self,
        *,
        app_sessions: SessionFactory,
        dispatcher_sessions: SessionFactory,
        registry: ConsumerRegistry,
        batch_size: int = 100,
        max_attempts: int = 10,
    ) -> None:
        self._app = app_sessions
        self._dispatcher = dispatcher_sessions
        self._registry = registry
        self._batch_size = batch_size
        self._max_attempts = max_attempts

    async def run_once(self) -> int:
        """Handle one batch. Returns the number of events claimed."""
        async with self._dispatcher() as dsession, dsession.begin():
            rows = (await dsession.execute(_CLAIM, {"limit": self._batch_size})).all()
            for row in rows:
                event = OutboxEvent(
                    row.id,
                    row.household_id,
                    row.aggregate,
                    row.aggregate_id,
                    row.type,
                    row.payload,
                    row.created_at,
                )
                if await self._dispatch(dsession, event, row.db_now):
                    await dsession.execute(_PROCESSED, {"event_id": event.id})
            return len(rows)

    async def _dispatch(self, dsession: AsyncSession, event: OutboxEvent, now: datetime) -> bool:
        """Run every pending consumer of `event`. True when none is left to retry."""
        states = await self._states(dsession, event.id)
        finished = True
        for consumer in self._registry.for_type(event.type):
            state = states.get(consumer.name)
            if state is not None and (state.delivered_at or state.dead_at):
                continue
            if state is not None and state.next_attempt_at and state.next_attempt_at > now:
                finished = False
                continue
            try:
                await self._deliver(consumer, event)
            except Exception as exc:
                attempts = (state.attempts if state else 0) + 1
                dead = attempts >= self._max_attempts
                # Only the exception class is stored and logged: messages can carry user data.
                await dsession.execute(
                    _RECORD_FAILURE,
                    {
                        "event_id": event.id,
                        "consumer": consumer.name,
                        "household_id": event.household_id,
                        "attempts": attempts,
                        "error": type(exc).__name__,
                        "delay": retry_delay_seconds(attempts),
                        "dead": dead,
                    },
                )
                log.warning(
                    "outbox consumer failed",
                    extra={
                        "event_id": event.id,
                        "consumer": consumer.name,
                        "error": type(exc).__name__,
                        "attempts": attempts,
                        "dead": dead,
                    },
                )
                finished = finished and dead
        return finished

    async def _deliver(self, consumer: Consumer, event: OutboxEvent) -> None:
        async with scope_for(self._app, event.household_id) as session:
            marked = await session.execute(
                _MARK_DELIVERED, {"event_id": event.id, "consumer": consumer.name}
            )
            if marked.first() is None:
                return  # already delivered by an earlier run
            await consumer.handler(session, event)

    @staticmethod
    async def _states(dsession: AsyncSession, event_id: int) -> Mapping[str, _State]:
        rows = (await dsession.execute(_STATES, {"event_id": event_id})).all()
        return {
            r.consumer: _State(r.delivered_at, r.attempts, r.next_attempt_at, r.dead_at)
            for r in rows
        }

    async def run_forever(
        self, dispatcher_url: str, *, poll_seconds: float = 5.0, stop: asyncio.Event | None = None
    ) -> None:
        """Loop until `stop` is set: drain batches, then wait for NOTIFY or the poll interval."""
        stop = stop or asyncio.Event()
        conn: Any = await psycopg.AsyncConnection.connect(
            libpq_url(dispatcher_url), autocommit=True
        )
        async with conn:
            await conn.execute(f"LISTEN {CHANNEL}")
            while not stop.is_set():
                while await self.run_once() >= self._batch_size:
                    pass
                async for _ in conn.notifies(timeout=poll_seconds, stop_after=1):
                    pass
