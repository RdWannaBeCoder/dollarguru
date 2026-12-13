"""FastAPI dependencies that put every request in a household scope (spec §4.7)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.core.ids import HouseholdId, UserId
from dollarguru.db.engine import SessionFactory
from dollarguru.db.session import household_scope


@dataclass(frozen=True, slots=True)
class Principal:
    """Who is calling and which household they act in."""

    user_id: UserId
    household_id: HouseholdId


async def current_principal() -> Principal:
    """Sign in with Apple arrives in M0.4. Until then every household route answers 401."""
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sign-in is not available yet")


def session_factory(request: Request) -> SessionFactory:
    factory: SessionFactory = request.app.state.session_factory
    return factory


async def household_session(
    principal: Annotated[Principal, Depends(current_principal)],
    factory: Annotated[SessionFactory, Depends(session_factory)],
) -> AsyncIterator[AsyncSession]:
    """One transaction per request, scoped to the principal's household.

    Commits when the endpoint returns and rolls back when it raises.
    """
    async with household_scope(
        factory, principal.household_id, user_id=principal.user_id
    ) as session:
        yield session
