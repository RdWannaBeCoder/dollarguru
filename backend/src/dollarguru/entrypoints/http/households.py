"""Households, people and consents. Every write honours `Idempotency-Key`."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.identity.application import households as svc
from dollarguru.contexts.identity.domain.household import ConsentKind, Relationship
from dollarguru.core.ids import HouseholdId
from dollarguru.db.engine import SessionFactory
from dollarguru.db.idempotency import (
    IdempotencyKeyInvalidError,
    IdempotencyKeyMismatchError,
    request_hash,
    run_once,
)
from dollarguru.db.session import household_scope
from dollarguru.db.web import Principal, current_principal, household_session, session_factory
from dollarguru.entrypoints.http.auth import AUTH_ERRORS
from dollarguru.entrypoints.http.deps import HouseholdActor, HouseholdTx, Identity
from dollarguru.entrypoints.http.schemas import (
    ConsentCreate,
    ConsentOut,
    HouseholdCreate,
    HouseholdOut,
    HouseholdPatch,
    PersonCreate,
    PersonOut,
    PersonPatch,
    Problem,
)
from dollarguru.entrypoints.http.wiring import make_tx

router = APIRouter(prefix="/v1", tags=["households"])
ERRORS: dict[int | str, dict[str, object]] = {
    **AUTH_ERRORS,
    403: {"model": Problem, "description": "The caller's role does not allow this"},
    404: {"model": Problem},
    409: {"model": Problem},
    422: {"description": "Invalid input"},
}
IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        description="Retry-safe key (8-200 chars); a retry returns the first response",
    ),
]


async def _idempotent(
    session: AsyncSession,
    request: Request,
    principal: Principal,
    key: str | None,
    body: BaseModel | None,
    status_code: int,
    handler: Callable[[], Awaitable[BaseModel]],
    now_source: Identity,
) -> JSONResponse:
    async def run() -> object:
        return (await handler()).model_dump(mode="json")

    try:
        replay = await run_once(
            session,
            user_id=principal.user_id,
            key=key,
            fingerprint=request_hash(
                request.method, request.url.path, body.model_dump(mode="json") if body else None
            ),
            now=now_source.clock.now(),
            status_code=status_code,
            handler=run,
        )
    except (IdempotencyKeyInvalidError, IdempotencyKeyMismatchError) as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"code": "idempotency_key_invalid", "message": str(exc)},
        ) from None
    return JSONResponse(replay.body, status_code=replay.status_code)


# ───────────── households


@router.post(
    "/households",
    operation_id="createHousehold",
    status_code=status.HTTP_201_CREATED,
    response_model=HouseholdOut,
    responses=ERRORS,
)
async def create_household(
    body: HouseholdCreate,
    request: Request,
    principal: Annotated[Principal, Depends(current_principal)],
    factory: Annotated[SessionFactory, Depends(session_factory)],
    deps: Identity,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Create a household with the caller as owner, and act in it from this session."""
    household_id = HouseholdId(deps.ids.new())
    async with household_scope(factory, household_id, user_id=principal.user_id) as session:
        tx = make_tx(session)

        async def handler() -> HouseholdOut:
            created = await svc.create_household(
                deps,
                tx,
                svc.NewHousehold(
                    household_id=household_id,
                    name=body.name,
                    base_currency=body.base_currency,
                    home_jurisdiction=body.home_jurisdiction,
                    my_display_name=body.me.display_name,
                    my_birth_date=body.me.birth_date,
                ),
                user_id=principal.user_id,
                session_id=principal.session_id,
            )
            return HouseholdOut.of(created)

        return await _idempotent(
            session, request, principal, idempotency_key, body, 201, handler, deps
        )


@router.get("/household", operation_id="getHousehold", responses=ERRORS)
async def get_household(tx: HouseholdTx, actor: HouseholdActor) -> HouseholdOut:
    """The household this session acts in."""
    return HouseholdOut.of(await svc.household(tx, actor))


@router.patch("/household", operation_id="updateHousehold", responses=ERRORS)
async def update_household(
    body: HouseholdPatch, tx: HouseholdTx, actor: HouseholdActor
) -> HouseholdOut:
    """Rename the household (owner). Currency and jurisdiction are fixed after creation."""
    return HouseholdOut.of(await svc.rename_household(tx, actor, body.name))


# ───────────── persons


@router.get("/persons", operation_id="listPersons", responses=ERRORS)
async def list_persons(tx: HouseholdTx, actor: HouseholdActor) -> list[PersonOut]:
    """Everyone whose finances the household models, with or without a login."""
    return [PersonOut.of(p) for p in await svc.persons(tx, actor)]


@router.post(
    "/persons",
    operation_id="createPerson",
    status_code=status.HTTP_201_CREATED,
    response_model=PersonOut,
    responses=ERRORS,
)
async def create_person(
    body: PersonCreate,
    request: Request,
    session: Annotated[AsyncSession, Depends(household_session)],
    principal: Annotated[Principal, Depends(current_principal)],
    actor: HouseholdActor,
    deps: Identity,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Add a partner, child or other person without a login (owner)."""
    tx = make_tx(session)

    async def handler() -> PersonOut:
        person = await svc.add_person(
            deps,
            tx,
            actor,
            display_name=body.display_name,
            birth_date=body.birth_date,
            relationship=Relationship(body.relationship),
            is_tax_filer=body.is_tax_filer,
        )
        return PersonOut.of(person)

    return await _idempotent(session, request, principal, idempotency_key, body, 201, handler, deps)


@router.patch("/persons/{person_id}", operation_id="updatePerson", responses=ERRORS)
async def update_person(
    person_id: UUID, body: PersonPatch, tx: HouseholdTx, actor: HouseholdActor, deps: Identity
) -> PersonOut:
    """Change a person's name, birth date or tax-filer flag (owner, or the person themself)."""
    person = await svc.update_person(
        deps,
        tx,
        actor,
        person_id,
        display_name=body.display_name,
        birth_date=body.birth_date,
        clear_birth_date="birth_date" in body.model_fields_set and body.birth_date is None,
        is_tax_filer=body.is_tax_filer,
    )
    return PersonOut.of(person)


# ───────────── consents


@router.get("/consents", operation_id="listConsents", responses=ERRORS)
async def list_consents(tx: HouseholdTx, actor: HouseholdActor) -> list[ConsentOut]:
    """Every consent ever given in the household, active and revoked."""
    return [ConsentOut.of(c) for c in await svc.consents(tx, actor)]


@router.post(
    "/consents",
    operation_id="grantConsent",
    status_code=status.HTTP_201_CREATED,
    response_model=ConsentOut,
    responses=ERRORS,
)
async def grant_consent(
    body: ConsentCreate,
    request: Request,
    session: Annotated[AsyncSession, Depends(household_session)],
    principal: Annotated[Principal, Depends(current_principal)],
    actor: HouseholdActor,
    deps: Identity,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Grant a consent for a person (owner, or the person themself)."""
    tx = make_tx(session)

    async def handler() -> ConsentOut:
        consent = await svc.grant_consent(
            deps, tx, actor, person_id=body.person_id, kind=ConsentKind(body.kind)
        )
        return ConsentOut.of(consent)

    return await _idempotent(session, request, principal, idempotency_key, body, 201, handler, deps)


@router.post("/consents/{consent_id}/revoke", operation_id="revokeConsent", responses=ERRORS)
async def revoke_consent(
    consent_id: UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(household_session)],
    principal: Annotated[Principal, Depends(current_principal)],
    actor: HouseholdActor,
    deps: Identity,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Revoke a consent. It stays on record with its revocation time."""
    tx = make_tx(session)

    async def handler() -> ConsentOut:
        return ConsentOut.of(await svc.revoke_consent(deps, tx, actor, consent_id))

    return await _idempotent(session, request, principal, idempotency_key, None, 200, handler, deps)
