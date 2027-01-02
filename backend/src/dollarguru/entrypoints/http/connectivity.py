"""Accounts, connections (Health Center) and their review actions (docs/specs/M1.1.md §4).

Reads need `household.read`; writes need `accounts.manage` (owners and adults). Every POST
honours `Idempotency-Key` and is audited on the household chain in the same transaction as the
change. Money is a decimal string. The API process never decrypts anything: it holds no
key-encryption key and no dg_cred pool; syncs, re-projections and credential deletion are
queued for the worker.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.connectivity.application import health
from dollarguru.contexts.connectivity.application.ports import RunRow, SuggestionRow
from dollarguru.contexts.identity.domain.roles import Permission, Role, allows
from dollarguru.contexts.ledger.application.accounts import AccountPatch, FindingRow, TxnRow
from dollarguru.core.money import Money
from dollarguru.db.web import Principal, household_principal, household_session
from dollarguru.entrypoints.connectivity import BoundWorkspace, SqlWorkspace
from dollarguru.entrypoints.http.auth import AUTH_ERRORS
from dollarguru.entrypoints.http.idempotent import IdempotencyKey, respond_once
from dollarguru.entrypoints.http.schemas import Problem

router = APIRouter(prefix="/v1", tags=["connectivity"])
ERRORS: dict[int | str, dict[str, object]] = {
    **AUTH_ERRORS,
    403: {"model": Problem, "description": "The caller's role does not allow this"},
    404: {"model": Problem},
    409: {"model": Problem},
    422: {"description": "Invalid input"},
}
TXN_PAGE_MAX = 200


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class MoneyOut(_Out):
    amount: str = Field(description='Decimal string in major units, e.g. "-3120.00"')
    currency: str

    @classmethod
    def of(cls, m: Money) -> MoneyOut:
        return cls(amount=str(m.to_decimal()), currency=m.currency.code)

    @classmethod
    def maybe(cls, m: Money | None) -> MoneyOut | None:
        return None if m is None else cls.of(m)


class FindingOut(_Out):
    id: UUID
    account_id: UUID
    check: str
    detail: dict[str, object]
    status: str
    fixable: bool
    first_seen_at: datetime

    @classmethod
    def of(cls, f: FindingRow) -> FindingOut:
        return cls(
            id=f.finding_id,
            account_id=f.account_id,
            check=f.check,
            detail=dict(f.detail),
            status=f.status,
            fixable=f.fixable,
            first_seen_at=f.first_seen_at,
        )


class AccountOut(_Out):
    id: UUID
    name: str
    nickname: str | None
    kind: str
    subtype: str | None
    side: Literal["asset", "liability"]
    currency: str
    registered_plan: str | None
    institution_id: UUID | None
    balance: MoneyOut | None
    available: MoneyOut | None
    balance_as_of: datetime | None
    stale: bool
    status: Literal["syncing", "synced", "needs_attention", "disconnected", "manual"]
    hidden: bool
    connection_ids: list[UUID]

    @classmethod
    def of(cls, v: health.AccountView) -> AccountOut:
        a = v.account
        return cls(
            id=a.account_id,
            name=a.name,
            nickname=a.nickname,
            kind=a.kind,
            subtype=a.subtype,
            side="liability" if v.side == "liability" else "asset",
            currency=a.currency,
            registered_plan=a.registered_plan,
            institution_id=a.institution_id,
            balance=MoneyOut.maybe(a.balance),
            available=MoneyOut.maybe(a.available),
            balance_as_of=a.balance_as_of,
            stale=v.stale,
            status=v.status.value,  # type: ignore[arg-type] - same five values
            hidden=a.status == "hidden",
            connection_ids=list(v.connection_ids),
        )


class AccountList(_Out):
    accounts: list[AccountOut]


class AccountRoute(_Out):
    connection_id: UUID
    adapter: str
    history_from: date | None


class AccountDetail(_Out):
    account: AccountOut
    routes: list[AccountRoute]
    findings: list[FindingOut]


class AccountUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    nickname: str | None = Field(default=None, max_length=80)
    clear_nickname: bool = False
    kind: str | None = None
    subtype: str | None = Field(default=None, max_length=40)
    hidden: bool | None = None
    registered_plan: str | None = Field(
        default=None,
        max_length=20,
        description="TFSA, RRSP, SPOUSAL_RRSP, FHSA, RESP, RRIF, LIRA, LIF, RDSP or DPSP, for an "
        "investment or GIC account. A sync never changes it back.",
    )
    clear_registered_plan: bool = Field(default=False, description="The account is no plan")


class DuplicateOut(_Out):
    review_id: UUID
    status: str


class TxnOut(_Out):
    id: UUID
    account_id: UUID
    posted_on: date | None
    authorized_at: datetime | None
    pending: bool
    amount: MoneyOut
    description: str
    kind: str
    source: str
    certainty: str
    superseded_by: UUID | None
    duplicate: DuplicateOut | None

    @classmethod
    def of(cls, t: TxnRow) -> TxnOut:
        return cls(
            id=t.txn_id,
            account_id=t.account_id,
            posted_on=t.posted_on,
            authorized_at=t.authorized_at,
            pending=t.posted_on is None,
            amount=MoneyOut.of(t.amount),
            description=t.description,
            kind=t.kind,
            source=t.source,
            certainty=t.certainty,
            superseded_by=t.superseded_by,
            duplicate=(
                DuplicateOut(review_id=t.duplicate_review_id, status=t.duplicate_review)
                if t.duplicate_review_id and t.duplicate_review
                else None
            ),
        )


class TxnPage(_Out):
    transactions: list[TxnOut]
    next_cursor: str | None = Field(description="Pass as `before` for the next (older) page")


class RepairOut(_Out):
    kind: Literal["retry", "relink", "import_fallback", "contact_institution"]
    reason: str
    params: dict[str, str]


class ConnectionOut(_Out):
    id: UUID
    institution_id: UUID | None
    institution_name: str | None
    adapter: str
    display_name: str | None
    status: Literal["healthy", "degraded", "needs_reauth", "broken", "disabled"]
    status_since: datetime
    error_code: str | None
    last_success_at: datetime | None
    next_sync_at: datetime | None
    syncing: bool
    account_ids: list[UUID]
    balance_at_risk: MoneyOut
    repair: RepairOut | None

    @classmethod
    def of(cls, v: health.ConnectionView) -> ConnectionOut:
        c = v.connection
        return cls(
            id=c.connection_id,
            institution_id=c.institution_id,
            institution_name=c.institution_name,
            adapter=c.adapter,
            display_name=c.display_name,
            status=c.status.value,  # type: ignore[arg-type] - conn_status enum values
            status_since=c.status_since,
            error_code=c.error.value if c.error else None,
            last_success_at=c.last_success_at,
            next_sync_at=c.next_sync_at,
            syncing=v.syncing,
            account_ids=list(v.account_ids),
            balance_at_risk=MoneyOut.of(v.balance_at_risk),
            repair=(
                RepairOut(
                    kind=v.repair.kind.value,  # type: ignore[arg-type] - RepairKind values
                    reason=v.repair.reason,
                    params=dict(v.repair.params),
                )
                if v.repair
                else None
            ),
        )


class HealthCenterOut(_Out):
    connections: list[ConnectionOut]
    needs_attention: int
    balance_at_risk: MoneyOut = Field(description="In CAD; FX at the dated Bank of Canada rate")
    at_risk_account_ids: list[UUID]
    rate_dates: list[date]
    as_of: datetime
    engine_version: str
    inputs_hash: str


class RunOut(_Out):
    id: UUID
    trigger: str
    started_at: datetime
    finished_at: datetime | None
    outcome: str | None
    error_code: str | None
    counts: dict[str, int]

    @classmethod
    def of(cls, r: RunRow) -> RunOut:
        return cls(
            id=r.run_id,
            trigger=r.trigger,
            started_at=r.started_at,
            finished_at=r.finished_at,
            outcome=r.outcome,
            error_code=r.error_code,
            counts=dict(r.counts),
        )


class NoticeOut(_Out):
    id: UUID
    institution_id: UUID
    severity: str
    title: str
    body: str
    starts_at: datetime
    ends_at: datetime | None


class SuggestionOut(_Out):
    id: UUID
    connection_id: UUID
    new_account_id: UUID
    candidate_account_id: UUID
    status: str


class AlternativeRouteOut(_Out):
    adapter: str
    action: Literal["import_statement", "connect_plaid"]
    label: str


class ConnectionDetailOut(_Out):
    connection: ConnectionOut
    runs: list[RunOut]
    notices: list[NoticeOut]
    link_suggestions: list[SuggestionOut]


class AlternativeRoutesOut(_Out):
    """Its own resource, not a field of ConnectionDetailOut: installed apps decode that strictly."""

    connection_id: UUID
    routes: list[AlternativeRouteOut] = Field(
        description="Other ways to bring this bank in today; a statement first while broken",
    )


class QueuedOut(_Out):
    connection_id: UUID
    queued: bool = Field(description="False when a run was already waiting")


class RefreshAllOut(_Out):
    queued: list[QueuedOut]


class RepairResultOut(_Out):
    action: RepairOut
    queued: bool


class DisconnectOut(_Out):
    connection_id: UUID
    unlinked_accounts: int


class ReviewOut(_Out):
    id: UUID
    txn_id: UUID
    duplicate_of_txn_id: UUID
    status: str


# ------------------------------------------------------------------------------------ deps


def workspace(request: Request) -> SqlWorkspace:
    ws: SqlWorkspace | None = getattr(request.app.state, "connectivity", None)
    if ws is None:  # pragma: no cover - create_app always sets it
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, {"code": "unavailable"})
    return ws


type Session = Annotated[AsyncSession, Depends(household_session)]
type Caller = Annotated[Principal, Depends(household_principal)]
type Ws = Annotated[SqlWorkspace, Depends(workspace)]


def _bound(ws: SqlWorkspace, session: AsyncSession, principal: Principal) -> BoundWorkspace:
    if principal.household_id is None:  # household_principal ensures it; never reached
        raise ValueError("principal has no household")
    return ws.on(session, principal.household_id)


def _require(principal: Principal, permission: Permission) -> None:
    role = Role(principal.role) if principal.role else None
    if role is None or not allows(role, permission):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "permission_denied", "message": f"your role may not {permission.value}"},
        )


def _actor(principal: Principal) -> str:
    return f"user:{principal.user_id}"


def _problem(exc: health.ConnectivityError) -> HTTPException:
    if isinstance(exc, health.NotFoundError):
        return HTTPException(status.HTTP_404_NOT_FOUND, {"code": "not_found", "message": str(exc)})
    if isinstance(exc, health.NotYoursError):
        return HTTPException(status.HTTP_403_FORBIDDEN, {"code": "not_yours", "message": str(exc)})
    if isinstance(exc, health.RefreshTooSoonError):
        seconds = max(1, int(exc.retry_after.total_seconds()))
        return HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            {"code": "refresh_too_soon", "message": f"try again in {seconds} s"},
            headers={"Retry-After": str(seconds)},
        )
    if isinstance(exc, health.InvalidInputError):
        return HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, {"code": "invalid_input", "message": str(exc)}
        )
    return HTTPException(status.HTTP_409_CONFLICT, {"code": "conflict", "message": str(exc)})


async def _write(
    session: AsyncSession,
    request: Request,
    principal: Principal,
    key: str | None,
    body: BaseModel | None,
    handler: Callable[[], Awaitable[BaseModel]],
    ws: SqlWorkspace,
    status_code: int = 200,
) -> JSONResponse:
    _require(principal, Permission.ACCOUNTS_MANAGE)

    async def guarded() -> BaseModel:
        try:
            return await handler()
        except health.ConnectivityError as exc:
            raise _problem(exc) from None

    return await respond_once(
        session, request, principal, key, body, status_code, guarded, ws.clock.now()
    )


# ------------------------------------------------------------------------------------ accounts


@router.get("/accounts", operation_id="listAccounts", responses=ERRORS)
async def list_accounts(session: Session, principal: Caller, ws: Ws) -> AccountList:
    """Every account of the household with its latest balance and FR-009 status."""
    _require(principal, Permission.HOUSEHOLD_READ)
    bound = _bound(ws, session, principal)
    views = await health.accounts_overview(bound, bound.household_id)
    return AccountList(accounts=[AccountOut.of(v) for v in views])


@router.get("/accounts/{account_id}", operation_id="getAccount", responses=ERRORS)
async def get_account(
    account_id: UUID, session: Session, principal: Caller, ws: Ws
) -> AccountDetail:
    """One account with its routes (FR-323), earliest history (FR-004) and open findings."""
    _require(principal, Permission.HOUSEHOLD_READ)
    bound = _bound(ws, session, principal)
    try:
        view, findings, routes = await health.account_detail(bound, bound.household_id, account_id)
    except health.ConnectivityError as exc:
        raise _problem(exc) from None
    return AccountDetail(
        account=AccountOut.of(view),
        routes=[
            AccountRoute(
                connection_id=cid,
                adapter=adapter,
                history_from=date.fromisoformat(h) if h else None,
            )
            for cid, adapter, h in routes
        ],
        findings=[FindingOut.of(f) for f in findings],
    )


@router.patch(
    "/accounts/{account_id}",
    operation_id="updateAccount",
    response_model=AccountOut,
    responses=ERRORS,
)
async def update_account(
    account_id: UUID,
    body: AccountUpdate,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Edit nickname, type, subtype or registered plan (FR-002), or hide the account (history is
    kept). Changing the type or plan files its linked transfers again."""
    bound = _bound(ws, session, principal)

    async def handler() -> AccountOut:
        view = await health.patch_account(
            bound,
            bound.household_id,
            account_id,
            AccountPatch(
                nickname=body.nickname,
                clear_nickname=body.clear_nickname,
                kind=body.kind,
                subtype=body.subtype,
                hidden=body.hidden,
                registered_plan=body.registered_plan,
                clear_registered_plan=body.clear_registered_plan,
            ),
            actor=_actor(principal),
        )
        return AccountOut.of(view)

    return await _write(session, request, principal, idempotency_key, body, handler, ws)


@router.post(
    "/accounts/{account_id}/confirm-type",
    operation_id="confirmAccountType",
    response_model=AccountOut,
    responses=ERRORS,
)
async def confirm_account_type(
    account_id: UUID,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """The type we guessed for an account the bank describes in a way we don't know is right."""
    bound = _bound(ws, session, principal)

    async def handler() -> AccountOut:
        return AccountOut.of(
            await health.confirm_type(
                bound, bound.household_id, account_id, actor=_actor(principal)
            )
        )

    return await _write(session, request, principal, idempotency_key, None, handler, ws)


def _cursor(value: str | None) -> tuple[date | None, UUID] | None:
    if value is None:
        return None
    day, sep, ident = value.partition("~")
    try:
        return (None if day == "pending" else date.fromisoformat(day), UUID(ident)) if sep else None
    except ValueError:
        return None


@router.get(
    "/accounts/{account_id}/transactions", operation_id="listAccountTransactions", responses=ERRORS
)
async def list_transactions(
    account_id: UUID,
    session: Session,
    principal: Caller,
    ws: Ws,
    before: Annotated[str | None, Query(max_length=80)] = None,
    limit: Annotated[int, Query(ge=1, le=TXN_PAGE_MAX)] = 50,
    include_superseded: bool = False,
) -> TxnPage:
    """Newest first; pending rows first and flagged; possible duplicates tagged (FR-007)."""
    _require(principal, Permission.HOUSEHOLD_READ)
    after = _cursor(before)
    if before is not None and after is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"code": "invalid_cursor", "message": "bad cursor"},
        )
    bound = _bound(ws, session, principal)
    try:
        rows = await health.transactions(
            bound,
            bound.household_id,
            account_id,
            before=after,
            limit=limit + 1,
            include_superseded=include_superseded,
        )
    except health.ConnectivityError as exc:
        raise _problem(exc) from None
    page, more = rows[:limit], len(rows) > limit
    last = page[-1] if page else None
    next_cursor = (
        f"{last.posted_on.isoformat() if last.posted_on else 'pending'}~{last.txn_id}"
        if more and last
        else None
    )
    return TxnPage(transactions=[TxnOut.of(t) for t in page], next_cursor=next_cursor)


# ------------------------------------------------------------------------------------ connections


def _center_out(c: health.HealthCenter) -> HealthCenterOut:
    return HealthCenterOut(
        connections=[ConnectionOut.of(v) for v in c.connections],
        needs_attention=c.needs_attention,
        balance_at_risk=MoneyOut.of(c.at_risk.total),
        at_risk_account_ids=list(c.at_risk.account_ids),
        rate_dates=sorted({r.as_of for r in c.at_risk.rates}),
        as_of=c.as_of,
        engine_version=c.at_risk.engine_version,
        inputs_hash=c.at_risk.inputs_hash,
    )


@router.get("/connections", operation_id="listConnections", responses=ERRORS)
async def list_connections(session: Session, principal: Caller, ws: Ws) -> HealthCenterOut:
    """The Health Center (FR-320): status per connection and the balance that may be stale."""
    _require(principal, Permission.HOUSEHOLD_READ)
    bound = _bound(ws, session, principal)
    return _center_out(await health.health_center(bound, bound.household_id))


@router.get(
    "/connections/{connection_id}/alternatives",
    operation_id="listAlternativeRoutes",
    responses=ERRORS,
)
async def list_alternative_routes(
    connection_id: UUID, session: Session, principal: Caller, ws: Ws
) -> AlternativeRoutesOut:
    """Other routes for this connection's bank (FR-323), from the institution's routing."""
    _require(principal, Permission.HOUSEHOLD_READ)
    bound = _bound(ws, session, principal)
    try:
        d = await health.connection_detail(bound, bound.household_id, connection_id)
    except health.ConnectivityError as exc:
        raise _problem(exc) from None
    return AlternativeRoutesOut(
        connection_id=connection_id,
        routes=[
            AlternativeRouteOut(
                adapter=a.adapter,
                action=a.action,  # type: ignore[arg-type] - the two actions above
                label=a.label,
            )
            for a in d.alternatives
        ],
    )


@router.get("/connections/{connection_id}", operation_id="getConnection", responses=ERRORS)
async def get_connection(
    connection_id: UUID, session: Session, principal: Caller, ws: Ws
) -> ConnectionDetailOut:
    """One connection with its last 20 runs, institution notices and link suggestions."""
    _require(principal, Permission.HOUSEHOLD_READ)
    bound = _bound(ws, session, principal)
    try:
        d = await health.connection_detail(bound, bound.household_id, connection_id)
    except health.ConnectivityError as exc:
        raise _problem(exc) from None
    return ConnectionDetailOut(
        connection=ConnectionOut.of(d.view),
        runs=[RunOut.of(r) for r in d.runs],
        notices=[
            NoticeOut(
                id=n.notice_id,
                institution_id=n.institution_id,
                severity=n.severity,
                title=n.title,
                body=n.body,
                starts_at=n.starts_at,
                ends_at=n.ends_at,
            )
            for n in d.notices
        ],
        link_suggestions=[_suggestion(s) for s in d.suggestions],
    )


def _suggestion(s: SuggestionRow) -> SuggestionOut:
    return SuggestionOut(
        id=s.suggestion_id,
        connection_id=s.connection_id,
        new_account_id=s.new_account_id,
        candidate_account_id=s.candidate_account_id,
        status=s.status,
    )


@router.post(
    "/connections/refresh",
    operation_id="refreshConnections",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=RefreshAllOut,
    responses=ERRORS,
)
async def refresh_connections(
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """App open: queue every connection not synced in the last hour (never 429)."""
    bound = _bound(ws, session, principal)

    async def handler() -> RefreshAllOut:
        queued = await health.refresh_on_open(bound, bound.household_id, actor=_actor(principal))
        return RefreshAllOut(
            queued=[
                QueuedOut(connection_id=q.connection_id, queued=q.job_id is not None)
                for q in queued
            ]
        )

    return await _write(session, request, principal, idempotency_key, None, handler, ws, 202)


@router.post(
    "/connections/{connection_id}/refresh",
    operation_id="refreshConnection",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=QueuedOut,
    responses={**ERRORS, 429: {"model": Problem, "description": "Refreshed too recently"}},
)
async def refresh_connection(
    connection_id: UUID,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Manual refresh (FR-008); at most one per adapter minimum interval (default 15 min)."""
    bound = _bound(ws, session, principal)

    async def handler() -> QueuedOut:
        q = await health.request_refresh(
            bound, bound.household_id, connection_id, actor=_actor(principal)
        )
        return QueuedOut(connection_id=q.connection_id, queued=q.job_id is not None)

    return await _write(session, request, principal, idempotency_key, None, handler, ws, 202)


@router.post(
    "/connections/{connection_id}/repair",
    operation_id="repairConnection",
    response_model=RepairResultOut,
    responses=ERRORS,
)
async def repair_connection(
    connection_id: UUID,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """FR-321: what fixes it. `retry` queues a run now; `relink` carries the link parameters
    once an aggregator is wired (M1.3)."""
    bound = _bound(ws, session, principal)

    async def handler() -> RepairResultOut:
        action, queued = await health.repair(
            bound, bound.household_id, connection_id, actor=_actor(principal)
        )
        return RepairResultOut(
            action=RepairOut(
                kind=action.kind.value,  # type: ignore[arg-type]
                reason=action.reason,
                params=dict(action.params),
            ),
            queued=queued is not None and queued.job_id is not None,
        )

    return await _write(session, request, principal, idempotency_key, None, handler, ws)


@router.post(
    "/connections/{connection_id}/disconnect",
    operation_id="disconnectConnection",
    response_model=DisconnectOut,
    responses=ERRORS,
)
async def disconnect_connection(
    connection_id: UUID,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Stop syncing: accounts keep their history (NFR-035); the credential is deleted."""
    bound = _bound(ws, session, principal)

    async def handler() -> DisconnectOut:
        n = await health.disconnect(
            bound, bound.household_id, connection_id, actor=_actor(principal)
        )
        return DisconnectOut(connection_id=connection_id, unlinked_accounts=n)

    return await _write(session, request, principal, idempotency_key, None, handler, ws)


# ------------------------------------------------------------------------------------ reviews


async def _review(
    review_id: UUID,
    confirm: bool,
    request: Request,
    session: AsyncSession,
    principal: Principal,
    ws: SqlWorkspace,
    key: str | None,
) -> JSONResponse:
    bound = _bound(ws, session, principal)

    async def handler() -> ReviewOut:
        r = await health.decide_duplicate(
            bound, bound.household_id, review_id, confirm=confirm, actor=_actor(principal)
        )
        return ReviewOut(
            id=r.review_id,
            txn_id=r.txn_id,
            duplicate_of_txn_id=r.duplicate_of_txn_id,
            status=r.status,
        )

    return await _write(session, request, principal, key, None, handler, ws)


@router.post(
    "/duplicates/{review_id}/confirm",
    operation_id="confirmDuplicate",
    response_model=ReviewOut,
    responses=ERRORS,
)
async def confirm_duplicate(
    review_id: UUID,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """FR-007: it is a duplicate; the newer row is superseded (nothing is deleted)."""
    return await _review(review_id, True, request, session, principal, ws, idempotency_key)


@router.post(
    "/duplicates/{review_id}/dismiss",
    operation_id="dismissDuplicate",
    response_model=ReviewOut,
    responses=ERRORS,
)
async def dismiss_duplicate(
    review_id: UUID,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """FR-007: not a duplicate; the row counts again and the pair is never asked again."""
    return await _review(review_id, False, request, session, principal, ws, idempotency_key)


async def _suggest(
    suggestion_id: UUID,
    accept: bool,
    request: Request,
    session: AsyncSession,
    principal: Principal,
    ws: SqlWorkspace,
    key: str | None,
) -> JSONResponse:
    bound = _bound(ws, session, principal)

    async def handler() -> SuggestionOut:
        s = await health.decide_suggestion(
            bound, bound.household_id, suggestion_id, accept=accept, actor=_actor(principal)
        )
        return _suggestion(s)

    return await _write(session, request, principal, key, None, handler, ws)


@router.post(
    "/link-suggestions/{suggestion_id}/accept",
    operation_id="acceptLinkSuggestion",
    response_model=SuggestionOut,
    responses=ERRORS,
)
async def accept_link_suggestion(
    suggestion_id: UUID,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """FR-323: same account; the route moves onto it and is re-projected."""
    return await _suggest(suggestion_id, True, request, session, principal, ws, idempotency_key)


@router.post(
    "/link-suggestions/{suggestion_id}/dismiss",
    operation_id="dismissLinkSuggestion",
    response_model=SuggestionOut,
    responses=ERRORS,
)
async def dismiss_link_suggestion(
    suggestion_id: UUID,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """FR-323: different accounts; both stay."""
    return await _suggest(suggestion_id, False, request, session, principal, ws, idempotency_key)


async def _finding(
    finding_id: UUID,
    fix: bool,
    request: Request,
    session: AsyncSession,
    principal: Principal,
    ws: SqlWorkspace,
    key: str | None,
) -> JSONResponse:
    bound = _bound(ws, session, principal)

    async def handler() -> FindingOut:
        f = await health.resolve_finding(
            bound, bound.household_id, finding_id, fix=fix, actor=_actor(principal)
        )
        return FindingOut.of(f)

    return await _write(session, request, principal, key, None, handler, ws)


@router.post(
    "/findings/{finding_id}/fix",
    operation_id="fixFinding",
    response_model=FindingOut,
    responses=ERRORS,
)
async def fix_finding(
    finding_id: UUID,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """FR-325: apply the check's fix (inverted signs: flip and re-project). 409 if none."""
    return await _finding(finding_id, True, request, session, principal, ws, idempotency_key)


@router.post(
    "/findings/{finding_id}/dismiss",
    operation_id="dismissFinding",
    response_model=FindingOut,
    responses=ERRORS,
)
async def dismiss_finding(
    finding_id: UUID,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """FR-325: the data is right as it is."""
    return await _finding(finding_id, False, request, session, principal, ws, idempotency_key)
