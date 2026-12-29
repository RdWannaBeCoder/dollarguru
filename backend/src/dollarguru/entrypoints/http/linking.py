"""Connect a bank through Plaid Link (docs/specs/M1.3.md §3.3, §4).

The API never holds Plaid's secret and can't open what it stores: it records the request,
seals Link's public token to the worker's intake key and queues the worker. The app polls the
session for the link token and, after Link, for the outcome. Writes need `accounts.manage`,
honour `Idempotency-Key` and are audited; the public token never reaches the audit chain, the
idempotency record (its fingerprint sees a masked value) or a log line.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.connectivity.application import health, linking
from dollarguru.contexts.connectivity.application.link_ports import (
    LinkAccount,
    LinkDiagnostics,
    LinkEvent,
    LinkSessionRow,
    Quota,
)
from dollarguru.contexts.identity.domain.roles import Permission
from dollarguru.core.secrets import SecretValue
from dollarguru.db.web import Principal, household_principal, household_session
from dollarguru.entrypoints.connectivity import SqlWorkspace, plaid_env
from dollarguru.entrypoints.http.connectivity import (
    ERRORS,
    _actor,
    _bound,
    _problem,
    _require,
    workspace,
)
from dollarguru.entrypoints.http.idempotent import IdempotencyKey, respond_once

router = APIRouter(prefix="/v1", tags=["linking"])
LINK_ERRORS: dict[int | str, dict[str, object]] = {
    **ERRORS,
    503: {"description": "Linking isn't available: Plaid isn't configured or no worker is ready"},
}

type Session = Annotated[AsyncSession, Depends(household_session)]
type Caller = Annotated[Principal, Depends(household_principal)]
type Ws = Annotated[SqlWorkspace, Depends(workspace)]

SessionStatus = Literal[
    "pending", "ready", "exchanging", "done", "duplicate", "failed", "expired", "exited"
]


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class BudgetOut(_Out):
    """Plaid's free plan counts every Item ever created (removing one frees nothing)."""

    environment: str
    items_used: int
    item_cap: int = Field(description="0 means no cap (Sandbox)")
    items_left: int | None
    warning: Literal["near", "at_cap"] | None = Field(
        description="`near` from 8 of 10 used; `at_cap` when Plaid may refuse new connections"
    )


def _budget(q: Quota | None) -> BudgetOut | None:
    if q is None:
        return None
    return BudgetOut(
        environment=q.environment,
        items_used=q.items_created,
        item_cap=q.item_cap,
        items_left=q.remaining,
        warning=linking.warn_level(q),  # type: ignore[arg-type] - the two values above
    )


class LinkSessionOut(_Out):
    id: UUID
    adapter: str
    mode: Literal["create", "update"]
    status: SessionStatus
    link_token: str | None = Field(
        description="Only while `ready`, and only to the member who opened the session"
    )
    expires_at: datetime
    connection_id: UUID | None
    error_code: str | None
    budget: BudgetOut | None = None

    @classmethod
    def of(cls, row: LinkSessionRow, budget: BudgetOut | None = None) -> LinkSessionOut:
        return cls(
            id=row.session_id,
            adapter=row.adapter,
            mode="update" if row.mode == "update" else "create",
            status=row.status,  # type: ignore[arg-type] - the table's CHECK holds these values
            link_token=row.link_token if row.status == "ready" else None,
            expires_at=row.expires_at,
            connection_id=row.connection_id,
            error_code=row.error_code,
            budget=budget,
        )


class LinkSessionCreate(_In):
    adapter: Literal["plaid"] = "plaid"
    mode: Literal["create", "update"] = "create"
    connection_id: UUID | None = None


class LinkInstitutionIn(_In):
    id: str | None = Field(default=None, max_length=64)
    name: str | None = Field(default=None, max_length=200)


class LinkAccountIn(_In):
    id: str = Field(min_length=1, max_length=128)
    name: str = Field(max_length=200)
    mask: str | None = Field(default=None, max_length=8)
    type: str | None = Field(default=None, max_length=40)
    subtype: str | None = Field(default=None, max_length=60)


class LinkSessionComplete(_In):
    public_token: SecretStr = Field(min_length=1, max_length=256)
    institution: LinkInstitutionIn = LinkInstitutionIn()
    accounts: list[LinkAccountIn] = Field(default_factory=list, max_length=linking.MAX_ACCOUNTS)


# Plain aliases, not `type`: those become named schemas the iOS generator would wrap.
ProviderId = Annotated[str | None, Field(max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]
LinkCode = Annotated[str | None, Field(max_length=64, pattern=r"^[A-Z0-9_]+$")]


class LinkSessionExit(_In):
    error_code: str | None = Field(
        default=None, max_length=64, pattern=r"^[A-Z0-9_]+$", description="Plaid's code only"
    )
    exit_status: str | None = Field(default=None, max_length=64, pattern=r"^[a-z0-9_]+$")
    provider_session_id: ProviderId = Field(
        default=None, description="Plaid's link_session_id, which its support asks for"
    )
    provider_request_id: ProviderId = None
    institution_id: str | None = Field(
        default=None, max_length=64, pattern=r"^[A-Za-z0-9_]+$", description="Plaid's `ins_…` id"
    )


class LinkEventIn(_In):
    """One step inside Link. Codes only: no institution, account, search term or message."""

    name: str = Field(max_length=64, pattern=r"^[A-Z0-9_]+$")
    at: AwareDatetime
    view: LinkCode = None
    error_code: LinkCode = None
    mfa_type: LinkCode = None


class LinkEventsIn(_In):
    provider_session_id: ProviderId = None
    events: list[LinkEventIn] = Field(min_length=1, max_length=50)


class LinkEventsOut(_Out):
    recorded: int = Field(description="0 when the session already holds its 500 events")


class ProviderOut(_Out):
    adapter: str
    enabled: bool = Field(description="A worker holding this environment's keys is running")
    environment: str
    budget: BudgetOut | None


class ProviderList(_Out):
    providers: list[ProviderOut]


def _environment() -> str | None:
    try:
        return plaid_env().value
    except RuntimeError, ValueError:  # a crossed or unknown DG_PLAID_ENV: linking is off
        return None


def _unavailable(exc: linking.LinkUnavailableError) -> HTTPException:
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE, {"code": exc.code, "message": str(exc)}
    )


async def _write(
    session: AsyncSession,
    request: Request,
    principal: Principal,
    key: str | None,
    body: BaseModel | None,
    handler: Callable[[], Awaitable[BaseModel]],
    ws: SqlWorkspace,
    status_code: int,
) -> JSONResponse:
    _require(principal, Permission.ACCOUNTS_MANAGE)

    async def guarded() -> BaseModel:
        try:
            return await handler()
        except linking.LinkUnavailableError as exc:
            raise _unavailable(exc) from None
        except health.ConnectivityError as exc:
            raise _problem(exc) from None

    return await respond_once(
        session, request, principal, key, body, status_code, guarded, ws.clock.now()
    )


@router.post(
    "/link-sessions",
    operation_id="createLinkSession",
    status_code=202,
    response_model=LinkSessionOut,
    responses=LINK_ERRORS,
)
async def create_link_session(
    body: LinkSessionCreate,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Start linking (or repairing) a bank. Poll the session until it is `ready`, then open Link
    with its token. The budget is returned so the app can warn before Link opens; the cap is
    never enforced here (Plaid refuses, and the session ends `failed` with `item_limit`)."""
    bound = _bound(ws, session, principal)

    async def handler() -> LinkSessionOut:
        started = await linking.start(
            bound,
            bound.household_id,
            user_id=principal.user_id,
            adapter=body.adapter,
            mode=body.mode,
            connection_id=body.connection_id,
            environment=_environment(),
            actor=_actor(principal),
        )
        return LinkSessionOut.of(started.session, _budget(started.quota))

    return await _write(session, request, principal, idempotency_key, body, handler, ws, 202)


@router.get(
    "/link-sessions/{session_id}",
    operation_id="getLinkSession",
    response_model=LinkSessionOut,
    responses=ERRORS,
)
async def get_link_session(
    session_id: UUID, session: Session, principal: Caller, ws: Ws
) -> LinkSessionOut:
    """The session as its opener sees it; another member's session is not found."""
    _require(principal, Permission.ACCOUNTS_MANAGE)
    bound = _bound(ws, session, principal)
    try:
        row = await linking.session(
            bound, bound.household_id, session_id, user_id=principal.user_id
        )
    except health.ConnectivityError as exc:
        raise _problem(exc) from None
    return LinkSessionOut.of(row)


@router.post(
    "/link-sessions/{session_id}/complete",
    operation_id="completeLinkSession",
    status_code=202,
    response_model=LinkSessionOut,
    responses=LINK_ERRORS,
)
async def complete_link_session(
    session_id: UUID,
    body: LinkSessionComplete,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Link succeeded: hand over its public token (sealed for the worker) and metadata. Poll the
    session until `done`, `duplicate` or `failed`."""
    bound = _bound(ws, session, principal)

    async def handler() -> LinkSessionOut:
        row = await linking.complete(
            bound,
            bound.household_id,
            session_id,
            user_id=principal.user_id,
            public_token=SecretValue(body.public_token.get_secret_value()),
            institution_ext_id=body.institution.id,
            institution_name=body.institution.name,
            accounts=[LinkAccount(a.id, a.name, a.mask, a.type, a.subtype) for a in body.accounts],
            actor=_actor(principal),
        )
        return LinkSessionOut.of(row)

    return await _write(session, request, principal, idempotency_key, body, handler, ws, 202)


@router.post(
    "/link-sessions/{session_id}/exit",
    operation_id="exitLinkSession",
    response_model=LinkSessionOut,
    responses=ERRORS,
)
async def exit_link_session(
    session_id: UUID,
    body: LinkSessionExit,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """The member closed Link. Send Plaid's error code if Link reported one (never its message)."""
    bound = _bound(ws, session, principal)

    async def handler() -> LinkSessionOut:
        await linking.exit_session(
            bound,
            bound.household_id,
            session_id,
            user_id=principal.user_id,
            error_code=body.error_code,
            actor=_actor(principal),
            diagnostics=LinkDiagnostics(
                provider_session_id=body.provider_session_id,
                provider_request_id=body.provider_request_id,
                exit_status=body.exit_status,
                institution_ext_id=body.institution_id,
            ),
        )
        row = await linking.session(
            bound, bound.household_id, session_id, user_id=principal.user_id
        )
        return LinkSessionOut.of(row)

    return await _write(session, request, principal, idempotency_key, body, handler, ws, 200)


@router.post(
    "/link-sessions/{session_id}/events",
    operation_id="recordLinkEvents",
    status_code=202,
    response_model=LinkEventsOut,
    responses=ERRORS,
)
async def record_link_events(
    session_id: UUID,
    body: LinkEventsIn,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Steps inside Plaid's screens, sent while Link is open so an attempt that never finishes
    still shows where it stopped. Accepted after the session ends too: Link doesn't order them."""
    bound = _bound(ws, session, principal)

    async def handler() -> LinkEventsOut:
        recorded = await linking.record_events(
            bound,
            bound.household_id,
            session_id,
            user_id=principal.user_id,
            provider_session_id=body.provider_session_id,
            events=[LinkEvent(e.name, e.at, e.view, e.error_code, e.mfa_type) for e in body.events],
        )
        return LinkEventsOut(recorded=recorded)

    return await _write(session, request, principal, idempotency_key, body, handler, ws, 202)


@router.get(
    "/providers", operation_id="listProviders", response_model=ProviderList, responses=ERRORS
)
async def list_providers(session: Session, principal: Caller, ws: Ws) -> ProviderList:
    """Which bank-linking providers work on this server, and Plaid's Item budget."""
    _require(principal, Permission.HOUSEHOLD_READ)
    bound = _bound(ws, session, principal)
    env = _environment()
    quota = None if env is None else await linking.quota(bound, bound.household_id, "plaid", env)
    return ProviderList(
        providers=[
            ProviderOut(
                adapter="plaid",
                enabled=quota is not None and quota.worker_ready,
                environment=env or "unconfigured",
                budget=_budget(quota),
            )
        ]
    )
