"""Defer the ledger's jobs inside the caller's transaction (docs/specs/M1.8.md §6)."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.application.jobs import JobQueue, defer

CLASSIFY_TASK = "ledger:classify"
SUGGEST_TASK = "ledger:suggest_categories"
LEDGER_QUEUE = "ledger"


class SqlLedgerJobs:
    def __init__(self, session: AsyncSession, queue: JobQueue) -> None:
        self._session = session
        self._queue = queue

    async def classify(self, household_id: UUID, span: tuple[date, date] | None) -> int | None:
        """One classification of a household runs at a time; the same days wait at most once
        (None: they are already waiting)."""
        start, end = span if span is not None else (None, None)
        lock = f"classify:{household_id}"
        try:
            async with self._session.begin_nested():
                return await defer(
                    self._queue,
                    CLASSIFY_TASK,
                    queue=LEDGER_QUEUE,
                    queueing_lock=f"{lock}:{start or ''}:{end or ''}",
                    lock=lock,
                    household_id=household_id,
                    start=start,
                    end=end,
                )
        except IntegrityError:
            return None

    async def suggest(self, household_id: UUID) -> int | None:
        """Ask Claude about what is still unknown; one run waits and one runs per household."""
        lock = f"suggest:{household_id}"
        try:
            async with self._session.begin_nested():
                return await defer(
                    self._queue,
                    SUGGEST_TASK,
                    queue=LEDGER_QUEUE,
                    queueing_lock=lock,
                    lock=lock,
                    household_id=household_id,
                )
        except IntegrityError:
            return None
