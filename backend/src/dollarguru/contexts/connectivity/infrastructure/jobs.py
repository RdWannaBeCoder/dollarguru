"""Defer connectivity jobs inside the caller's transaction (spec §6).

Each job has a queueing lock per connection, so at most one sync (and one re-projection) waits
per connection; a second request while one waits is a no-op rather than an error. The defer
runs in a savepoint, so a refused duplicate does not abort the caller's transaction.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.application.jobs import JobQueue, defer

SYNC_TASK = "connectivity:sync_connection"
REPROJECT_TASK = "connectivity:reproject"
FORGET_TASK = "connectivity:forget_credential"
PARSE_IMPORT_TASK = "connectivity:parse_import"
EXTRACT_IMPORT_TASK = "connectivity:extract_import"
LINK_TOKEN_TASK = "connectivity:create_link_token"  # noqa: S105  # nosec B105 - a task name, not a secret
COMPLETE_LINK_TASK = "connectivity:complete_link"
MEMBER_LEFT_TASK = "connectivity:disconnect_member"
LINK_QUEUE = "link"  # its own queue: a person is waiting on the phone (M1.3 §3.3)
SYNC_QUEUE = "sync"
IMPORT_QUEUE = "imports"


def sync_lock(connection_id: UUID) -> str:
    return f"sync:{connection_id}"


class SqlConnectivityJobs:
    def __init__(self, session: AsyncSession, queue: JobQueue) -> None:
        self._session = session
        self._queue = queue

    async def _defer(
        self, task: str, lock: str, scheduled_at: datetime | None = None, **args: object
    ) -> int | None:
        try:
            async with self._session.begin_nested():
                return await defer(
                    self._queue,
                    task,
                    queue=SYNC_QUEUE,
                    queueing_lock=lock,
                    scheduled_at=scheduled_at,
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

    async def disconnect_member(self, household_id: UUID, person_id: UUID) -> int | None:
        return await defer(
            self._queue, MEMBER_LEFT_TASK, queue=SYNC_QUEUE,
            household_id=household_id, person_id=person_id,
        )  # fmt: skip

    async def reproject(
        self, household_id: UUID, connection_id: UUID, *, since: datetime | None = None
    ) -> int | None:
        if since is None:
            return await self._defer(
                REPROJECT_TASK,
                f"reproject:{connection_id}",
                household_id=household_id,
                connection_id=connection_id,
            )
        return await self._defer(
            REPROJECT_TASK,
            f"reproject:{connection_id}",
            household_id=household_id,
            connection_id=connection_id,
            since=since,  # a datetime is a date: stored as ISO text
        )

    async def followup(self, household_id: UUID, connection_id: UUID, at: datetime) -> int | None:
        # Its own queueing lock per slot, so the 2- and 10-minute follow-ups can both wait; the
        # per-connection `lock` still keeps them from running alongside another sync.
        return await self._defer(
            SYNC_TASK,
            f"followup:{connection_id}@{at.isoformat()}",
            scheduled_at=at,
            household_id=household_id,
            connection_id=connection_id,
            trigger="followup",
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

    async def _defer_link(self, task: str, household_id: UUID, session_id: UUID) -> int | None:
        try:
            async with self._session.begin_nested():
                return await defer(
                    self._queue,
                    task,
                    queue=LINK_QUEUE,
                    queueing_lock=f"{task}:{session_id}",
                    lock=f"link:{session_id}",
                    household_id=household_id,
                    session_id=session_id,
                )
        except IntegrityError:
            return None  # one is already waiting for this session

    async def link_token(self, household_id: UUID, session_id: UUID) -> int | None:
        return await self._defer_link(LINK_TOKEN_TASK, household_id, session_id)

    async def complete_link(self, household_id: UUID, session_id: UUID) -> int | None:
        return await self._defer_link(COMPLETE_LINK_TASK, household_id, session_id)

    async def forget_credential(self, household_id: UUID, connection_id: UUID) -> int | None:
        return await self._defer(
            FORGET_TASK,
            f"forget:{connection_id}",
            household_id=household_id,
            connection_id=connection_id,
        )
