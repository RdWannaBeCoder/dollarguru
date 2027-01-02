"""Household-scoped sessions: the only way application code should touch the database.

Row-level security reads transaction-local settings: `app.household_id` and `app.user_id`
(docs/specs/M0.3.md F4/F5), and `app.full_view` for background jobs (M1.12 §3.2). Without
`app.full_view`, the accounts people keep private are visible to their owners only, and to nobody
when the session names no person. Each scope opens ONE transaction, sets them with
`set_config(..., true)` and commits or rolls back on exit, so a pooled connection never carries
a household into the next request. If code inside a scope commits early, the next statement
starts a new transaction without the settings and sees no household rows: it fails closed.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.core.ids import HouseholdId, UserId
from dollarguru.db.engine import SessionFactory

type AbstractScope = AbstractAsyncContextManager[AsyncSession]

_SET_SCOPE = text(
    "SELECT set_config('app.household_id', :household, true), "
    "set_config('app.user_id', :user, true), "
    "set_config('app.full_view', :full, true)"
)


def _str(value: UUID | None) -> str:
    return "" if value is None else str(value)


@asynccontextmanager
async def _scope(
    factory: SessionFactory,
    household_id: UUID | None,
    user_id: UUID | None,
    *,
    full_view: bool = False,
) -> AsyncIterator[AsyncSession]:
    async with factory() as session, session.begin():
        await session.execute(
            _SET_SCOPE,
            {
                "household": _str(household_id),
                "user": _str(user_id),
                "full": "on" if full_view else "",
            },
        )
        yield session


def household_scope(
    factory: SessionFactory, household_id: HouseholdId, *, user_id: UserId | None = None
) -> AbstractScope:
    """One transaction that sees one household's rows, as far as `user_id` may see them."""
    return _scope(factory, household_id, user_id)


def job_scope(factory: SessionFactory, household_id: HouseholdId) -> AbstractScope:
    """One transaction that sees all of one household, private accounts too.

    For background jobs and the command line only: what it reads must never go into an answer to
    a person. An architecture test keeps it out of the API (M1.12 §3.2).
    """
    return _scope(factory, household_id, None, full_view=True)


def user_scope(factory: SessionFactory, user_id: UserId) -> AbstractScope:
    """One transaction for a signed-in user before a household is chosen (sign-in, M0.4)."""
    return _scope(factory, None, user_id)


def system_scope(factory: SessionFactory) -> AbstractScope:
    """One transaction with no household: reference data and system audit/outbox rows only."""
    return _scope(factory, None, None)


def scope_for(factory: SessionFactory, household_id: UUID | None) -> AbstractScope:
    """Job scope when an id is given, system scope otherwise (outbox consumers)."""
    return _scope(factory, household_id, None, full_view=household_id is not None)
