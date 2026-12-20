"""Defer connectivity jobs inside the caller's transaction (spec §6).

Each job has a queueing lock per connection, so at most one sync (and one re-projection) waits
per connection; a second request while one waits is a no-op rather than an error. The defer
runs in a savepoint, so a refused duplicate does not abort the caller's transaction.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.application.jobs import JobQueue, defer

SYNC_TASK = "connectivity:sync_connection"
REPROJECT_TASK = "connectivity:reproject"
FORGET_TASK = "connectivity:forget_credential"
PARSE_IMPORT_TASK = "connectivity:parse_import"
EXTRACT_IMPORT_TASK = "connectivity:extract_import"
SYNC_QUEUE = "sync"
IMPORT_QUEUE = "imports"


def sync_lock(connection_id: UUID) -> str:
    return f"sync:{connection_id}"


class SqlConnectivityJobs:
    def __init__(self, session: AsyncSession, queue: JobQueue) -> None:
        self._session = session
        self._queue = queue

    async def _defer(self, task: str, lock: str, **args: object) -> int | None:
        try:
            async with self._session.begin_nested():
                return await defer(
                    self._queue,
                    task,
                    queue=SYNC_QUEUE,
                    queueing_lock=lock,
                    # One connection never has two jobs running at once (sync and reproject
                    # both write its rows).
                    lock=f"connection:{args['connection_id']}",
                    **args,
                )
        except IntegrityError:
            return None  # one is already waiting for this connection

    async def sync(self, household_id: UUID, connection_id: UUID, trigger: str) -> int | None:
        return await self._defer(
            SYNC_TASK,
            sync_lock(connection_id),
            household_id=household_id,
            connection_id=connection_id,
            trigger=trigger,
        )

    async def reproject(self, household_id: UUID, connection_id: UUID) -> int | None:
        return await self._defer(
            REPROJECT_TASK,
            f"reproject:{connection_id}",
            household_id=household_id,
            connection_id=connection_id,
        )

    async def _defer_import(self, task: str, household_id: UUID, batch_id: UUID) -> int | None:
        try:
            async with self._session.begin_nested():
                return await defer(
                    self._queue,
                    task,
                    queue=IMPORT_QUEUE,
                    queueing_lock=f"{task}:{batch_id}",
                    lock=f"import:{batch_id}",
                    household_id=household_id,
                    batch_id=batch_id,
                )
        except IntegrityError:
            return None  # one is already waiting for this batch

    async def parse_import(self, household_id: UUID, batch_id: UUID) -> int | None:
        return await self._defer_import(PARSE_IMPORT_TASK, household_id, batch_id)

    async def extract_import(self, household_id: UUID, batch_id: UUID) -> int | None:
        return await self._defer_import(EXTRACT_IMPORT_TASK, household_id, batch_id)

    async def forget_credential(self, household_id: UUID, connection_id: UUID) -> int | None:
        return await self._defer(
            FORGET_TASK,
            f"forget:{connection_id}",
            household_id=household_id,
            connection_id=connection_id,
        )
