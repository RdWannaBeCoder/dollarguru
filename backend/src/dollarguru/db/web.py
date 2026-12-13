"""FastAPI dependencies that put every request in a user or household scope (M0.3 §4.7, M0.4).

`db` imports only `core`, so it does not know how a token is resolved: the api app puts a
`PrincipalResolver` on `app.state.principal_resolver` (the identity context's), and these
dependencies ask it. Without one, every protected route answers 401.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Protocol
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.core.ids import HouseholdId, UserId
from dollarguru.db.engine import SessionFactory
from dollarguru.db.session import household_scope, user_scope


@dataclass(frozen=True, slots=True)
class Principal:
    """Who is calling, through which session, and which household they act in (if any)."""

    user_id: UserId
    household_id: HouseholdId | None
    role: str | None = None
    session_id: UUID | None = None
    kind: str = "app"  # "app" (bearer token) or "console" (cookie)
    device_id: UUID | None = None
    step_up_at: datetime | None = None
    passkey_at: datetime | None = None  # console: last passkey assertion (ops step-up, M0.8)


class PrincipalResolver(Protocol):
    async def __call__(self, request: Request) -> Principal | None:
        """The caller, or None when the request carries no valid credentials."""
        ...


_UNAUTHENTICATED = HTTPException(
    status.HTTP_401_UNAUTHORIZED,
    {"code": "authentication_failed", "message": "sign in again"},
    headers={"WWW-Authenticate": "Bearer"},
)


async def current_principal(request: Request) -> Principal:
    resolver: PrincipalResolver | None = getattr(request.app.state, "principal_resolver", None)
    principal = await resolver(request) if resolver is not None else None
    if principal is None:
        raise _UNAUTHENTICATED
    return principal


async def household_principal(
    principal: Annotated[Principal, Depends(current_principal)],
) -> Principal:
    if principal.household_id is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"code": "household_required", "message": "create or select a household first"},
        )
    return principal


def session_factory(request: Request) -> SessionFactory:
    factory: SessionFactory = request.app.state.session_factory
    return factory


async def household_session(
    principal: Annotated[Principal, Depends(household_principal)],
    factory: Annotated[SessionFactory, Depends(session_factory)],
) -> AsyncIterator[AsyncSession]:
    """One transaction per request, scoped to the principal's household.

    Commits when the endpoint returns and rolls back when it raises.
    """
    household_id = principal.household_id
    if household_id is None:  # pragma: no cover - household_principal already refused it
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "household_required"})
    async with household_scope(factory, household_id, user_id=principal.user_id) as session:
        yield session


async def user_session(
    principal: Annotated[Principal, Depends(current_principal)],
    factory: Annotated[SessionFactory, Depends(session_factory)],
) -> AsyncIterator[AsyncSession]:
    """One transaction scoped to the caller's login only (no household rows visible)."""
    async with user_scope(factory, principal.user_id) as session:
        yield session
