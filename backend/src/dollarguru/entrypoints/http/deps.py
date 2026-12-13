"""Shared FastAPI dependencies for the identity routers."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.identity.application.context import IdentityDeps, Tx
from dollarguru.contexts.identity.application.households import Actor
from dollarguru.contexts.identity.domain.errors import HouseholdRequiredError
from dollarguru.contexts.identity.domain.roles import Role
from dollarguru.db.web import Principal, household_principal, household_session, user_session
from dollarguru.entrypoints.http.wiring import make_tx

# Per client address, per minute.
LIMIT_CHALLENGE = 30
LIMIT_SIGN_IN = 10
LIMIT_REFRESH = 30


def identity(request: Request) -> IdentityDeps:
    deps: IdentityDeps | None = getattr(request.app.state, "identity", None)
    if deps is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            {"code": "sign_in_unavailable", "message": "sign-in is not configured on this server"},
        )
    return deps


def client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def limit(request: Request, deps: IdentityDeps, bucket: str, per_minute: int) -> None:
    deps.limiter.hit(f"{bucket}:{client_key(request)}", limit=per_minute, now=deps.clock.now())


async def user_tx(session: Annotated[AsyncSession, Depends(user_session)]) -> Tx:
    return make_tx(session)


async def household_tx(session: Annotated[AsyncSession, Depends(household_session)]) -> Tx:
    return make_tx(session)


async def actor(principal: Annotated[Principal, Depends(household_principal)]) -> Actor:
    if principal.household_id is None:  # household_principal already refuses this
        raise HouseholdRequiredError("select a household first")
    return Actor(
        user_id=principal.user_id,
        household_id=principal.household_id,
        role=Role(principal.role) if principal.role else None,
    )


Identity = Annotated[IdentityDeps, Depends(identity)]
UserTx = Annotated[Tx, Depends(user_tx)]
HouseholdTx = Annotated[Tx, Depends(household_tx)]
HouseholdActor = Annotated[Actor, Depends(actor)]
