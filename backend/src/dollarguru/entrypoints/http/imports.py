"""Statement imports and manual entry (docs/specs/M1.2.md §4).

Reads need `household.read`; writes need `accounts.manage`. Every POST honours
`Idempotency-Key` and is audited in the same transaction as the change. The API process holds
no key-encryption key: an upload is sealed to the worker's intake key and parsed there; the
preview is read back from what the worker stored. Money is a decimal string.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable, Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.connectivity.application import entries, health, imports
from dollarguru.contexts.connectivity.application import import_investments as investing
from dollarguru.contexts.connectivity.application.import_ports import BatchRow
from dollarguru.contexts.connectivity.domain.importers.model import MAX_BYTES, StatementError
from dollarguru.contexts.identity.domain.roles import Permission
from dollarguru.contexts.ledger.application.accounts import LedgerError
from dollarguru.core.currency import DEFAULT_CURRENCIES
from dollarguru.core.errors import MoneyError
from dollarguru.core.money import Money
from dollarguru.db.web import Principal, household_principal, household_session
from dollarguru.entrypoints.connectivity import SqlWorkspace, llm_settings
from dollarguru.entrypoints.http.connectivity import (
    ERRORS,
    AccountOut,
    MoneyOut,
    _actor,
    _bound,
    _require,
    workspace,
)
from dollarguru.entrypoints.http.idempotent import IdempotencyKey, respond_once

router = APIRouter(prefix="/v1", tags=["imports"])
ROWS_MAX = 500

type Session = Annotated[AsyncSession, Depends(household_session)]
type Caller = Annotated[Principal, Depends(household_principal)]
type Ws = Annotated[SqlWorkspace, Depends(workspace)]


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MoneyIn(_In):
    amount: str = Field(pattern=r"^-?\d{1,13}(\.\d{1,4})?$", description='e.g. "-12.50"')
    currency: str = Field(pattern=r"^[A-Z]{3}$")

    def money(self) -> Money:
        try:
            return Money.from_json({"amount": self.amount, "currency": self.currency})
        except (KeyError, MoneyError, ValueError) as exc:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                {"code": "invalid_money", "message": str(exc)},
            ) from None


ImportStatus = Literal[
    "parsing", "needs_input", "extracting", "ready", "committed", "discarded", "failed", "undone"
]


class ImportOut(_Out):
    id: UUID
    status: ImportStatus
    needs: Literal["date_format", "mapping", "unknown_pdf", "accounts"] | None
    format: Literal["pdf", "ofx", "qif", "csv"]
    parser: str | None
    institution_id: UUID | None
    person_id: UUID | None
    document_id: UUID | None
    connection_id: UUID | None
    period_from: date | None
    period_to: date | None
    counts: dict[str, int]
    checks_ok: bool | None
    error_code: str | None
    duplicate_of: UUID | None
    created_at: datetime
    committed_at: datetime | None
    undone_at: datetime | None

    @classmethod
    def of(cls, b: BatchRow) -> ImportOut:
        return cls(
            id=b.batch_id,
            status=b.status,  # type: ignore[arg-type] - the table's check constraint
            needs=b.needs,  # type: ignore[arg-type]
            format=b.format,  # type: ignore[arg-type]
            parser=b.parser,
            institution_id=b.institution_id,
            person_id=b.person_id,
            document_id=b.document_id,
            connection_id=b.connection_id,
            period_from=b.period_from,
            period_to=b.period_to,
            counts={k: int(v) for k, v in b.counts.items()},
            checks_ok=b.checks_ok,
            error_code=b.error_code,
            duplicate_of=b.duplicate_of,
            created_at=b.created_at,
            committed_at=b.committed_at,
            undone_at=b.undone_at,
        )


class ImportList(_Out):
    imports: list[ImportOut]


class CheckOut(_Out):
    verdict: Literal["pass", "fail", "not_applicable"]
    rows: list[int] = Field(description="Indexes of the rows that fail it")
    difference: MoneyOut | None


class ImportAccountOut(_Out):
    key: str
    name: str | None
    kind: str | None
    currency: str
    mask: str | None
    target: str | None = Field(description='A ledger account id, "new", or null: not chosen yet')
    opening: MoneyOut | None
    closing: MoneyOut | None
    closing_on: date | None
    checks_ok: bool | None
    checks: dict[str, CheckOut]


class ImportRowOut(_Out):
    index: int
    account: str
    posted_on: date
    amount: MoneyOut
    description: str
    balance_after: MoneyOut | None
    confidence: str | None = Field(description="0.00-1.00, Claude extraction only")
    in_text_layer: bool | None
    flagged: bool = Field(description="A statement check fails on this row")


class MappingNeedOut(_Out):
    header: list[str] | None
    sample: list[list[str]]
    columns: int


class ImportDetailOut(_Out):
    batch: ImportOut
    extractor: str | None
    review_required: bool = Field(description="Claude read it: check every row before commit")
    warnings: list[str]
    accounts: list[ImportAccountOut]
    rows: list[ImportRowOut]
    rows_total: int
    date_format_choices: list[str]
    mapping_needed: MappingNeedOut | None


class ImportAnswers(_In):
    date_format: str | None = Field(default=None, max_length=20)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    mapping: dict[str, Any] | None = Field(
        default=None, description="Column indexes: date, description[], amounts or debit/credit"
    )
    save_mapping: bool = False
    targets: dict[str, str] | None = Field(
        default=None, description='File account key → ledger account id or "new"'
    )
    institution_id: UUID | None = None
    person_id: UUID | None = None
    outside_rows: list[Annotated[int, Field(ge=0)]] | None = Field(
        default=None,
        max_length=5000,
        description="Indexes of every purchase on an investment account that was paid from "
        "outside it, so it counts as a contribution. Replaces the earlier choice.",
    )


class CommitIn(_In):
    force: bool = Field(default=False, description="Commit although a statement check failed")
    names: dict[str, str] | None = Field(
        default=None,
        max_length=100,
        description='Names for the accounts whose target is "new": file account key → name. '
        "Left out: the bank and account type.",
    )
    include_positions: bool = Field(
        default=False,
        description="Also keep the positions and GIC terms of `GET /v1/imports/{id}/investments`. "
        "Send true only after showing them. They never change a balance.",
    )


type ActivityName = Literal[
    "contribution", "deposit", "withdrawal", "grant", "buy", "sell", "dividend", "interest",
    "reinvestment", "fee", "tax", "position_transfer", "other",
]  # fmt: skip


class ImportInvestmentAccountOut(_Out):
    key: str
    registered_plan: str | None = Field(description="Proposed for a new account")
    cash: MoneyOut | None


class ImportActivityOut(_Out):
    index: int = Field(description="The row's index in `GET /v1/imports/{id}`")
    activity: ActivityName
    enters_ledger: bool = Field(description="False: it happens inside the account")
    from_outside: bool = Field(description="A purchase you marked as paid from outside")


class ImportPositionOut(_Out):
    account: str
    name: str
    symbol: str | None
    units: str | None
    price: str | None
    value: MoneyOut | None
    as_of: date | None
    book_cost: MoneyOut | None
    flagged: bool = Field(description="A statement check fails on it")


class ImportGicOut(_Out):
    account: str
    name: str
    principal: MoneyOut
    rate_percent: str | None = Field(description='As printed: "4.25" is 4.25% a year')
    issued_on: date | None
    matures_on: date | None
    compounding: str | None
    payout: str | None
    redeemable: bool | None
    maturity_value: MoneyOut | None = Field(description="Only when printed, never calculated")
    flagged: bool


class ImportInvestmentsOut(_Out):
    import_id: UUID
    accounts: list[ImportInvestmentAccountOut]
    rows: list[ImportActivityOut]
    positions: list[ImportPositionOut]
    gics: list[ImportGicOut]
    positions_kept: bool | None = Field(description="null until the import is committed")


class DocumentDeleteOut(_Out):
    document_id: UUID
    discarded_imports: int


class OwnerIn(_In):
    person_id: UUID
    share_bps: int = Field(ge=1, le=10_000)


def _plain_enum(schema: dict[str, Any]) -> None:
    """Published as the plain enum it always was; the null choice would break the contract."""
    schema.update(next(s for s in schema.pop("anyOf") if s["type"] != "null"))
    schema.pop("default", None)


class ManualAccountIn(_In):
    name: str = Field(min_length=1, max_length=120)
    kind: str
    subtype: str | None = Field(default=None, max_length=40)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    institution_id: UUID | None = None
    owners: list[OwnerIn] = Field(default_factory=list[OwnerIn], max_length=10)
    visibility: Literal["shared", "balance_only", "private"] | None = Field(
        default=None,
        json_schema_extra=_plain_enum,
        description="Left out: Shared in a household of one, Private once two people sign in",
    )
    opened_on: date | None = None
    opening_balance: MoneyIn | None = None
    opening_on: date | None = None


class BalanceIn(_In):
    amount: MoneyIn
    on: date


class BalanceOut(_Out):
    account_id: UUID
    on: date
    amount: MoneyOut


class ManualTxnIn(_In):
    posted_on: date
    amount: MoneyIn
    description: str = Field(min_length=1, max_length=200)
    kind: str | None = None


class CorrectTxnIn(ManualTxnIn):
    account_id: UUID


class ManualTxnOut(_Out):
    id: UUID
    account_id: UUID
    suspected_duplicates: int = Field(description="Rows it is held against for your review")


class VoidOut(_Out):
    id: UUID
    voided: bool


# ------------------------------------------------------------------------------------ helpers


def _problem(code: str, message: str, http: int) -> HTTPException:
    return HTTPException(http, {"code": code, "message": message})


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, imports.ImportFlowError):
        return _problem(exc.code, str(exc), exc.status)
    if isinstance(exc, LedgerError):
        return _problem(exc.code, str(exc), exc.status)
    if isinstance(exc, health.ConnectivityError):  # pragma: no cover - not raised here today
        return _problem("conflict", str(exc), status.HTTP_409_CONFLICT)
    raise exc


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
        except (imports.ImportFlowError, LedgerError) as exc:
            raise _http(exc) from None

    return await respond_once(
        session, request, principal, key, body, status_code, guarded, ws.clock.now()
    )


def claude_limits() -> imports.ClaudeLimits:
    # The API never holds the Anthropic key; the worker reports a missing key on the batch.
    enabled = os.environ.get("DG_LLM_EXTRACTION", "on") != "off"
    return imports.ClaudeLimits(enabled, llm_settings())


def _checks(raw: Mapping[str, Any]) -> dict[str, CheckOut]:
    out: dict[str, CheckOut] = {}
    for name, r in (raw.get("results") or {}).items():
        diff = r.get("difference")
        out[name] = CheckOut(
            verdict=r["verdict"],
            rows=list(r.get("rows") or []),
            difference=MoneyOut.of(Money.from_json(diff)) if diff else None,
        )
    return out


def detail_out(p: imports.Preview, offset: int, limit: int) -> ImportDetailOut:
    st = p.statement
    targets = p.batch.options.get("targets") or {}
    accounts: list[ImportAccountOut] = []
    flagged: set[int] = set()
    for a in st.accounts if st else ():
        raw = p.checks.get(a.key) or {}
        checks = _checks(raw)
        for c in checks.values():
            if c.verdict == "fail":
                flagged.update(c.rows)
        accounts.append(
            ImportAccountOut(
                key=a.key,
                name=a.name,
                kind=a.kind,
                currency=a.currency,
                mask=a.mask,
                target=targets.get(a.key),
                opening=MoneyOut.maybe(a.opening),
                closing=MoneyOut.maybe(a.closing),
                closing_on=a.closing_on or a.period_to,
                checks_ok=raw.get("ok"),
                checks=checks,
            )
        )
    rows = list(st.rows) if st else []
    page = [
        ImportRowOut(
            index=i,
            account=r.account_key,
            posted_on=r.posted_on,
            amount=MoneyOut.of(r.amount),
            description=r.description,
            balance_after=MoneyOut.maybe(r.balance_after),
            confidence=None if r.confidence is None else str(r.confidence),
            in_text_layer=r.in_text_layer,
            flagged=i in flagged,
        )
        for i, r in enumerate(rows)
        if offset <= i < offset + limit
    ]
    mapping = p.needs.get("mapping") if p.batch.needs == "mapping" else None
    return ImportDetailOut(
        batch=ImportOut.of(p.batch),
        extractor=p.extractor,
        review_required=p.review_required,
        warnings=list(st.warnings) if st else [],
        accounts=accounts,
        rows=page,
        rows_total=len(rows),
        date_format_choices=list(p.needs.get("date_formats") or [])
        if p.batch.needs == "date_format"
        else [],
        mapping_needed=MappingNeedOut(
            header=mapping.get("header"),
            sample=[list(map(str, r)) for r in mapping.get("sample") or []],
            columns=int(mapping.get("columns") or 0),
        )
        if mapping
        else None,
    )


def _plain(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def investments_out(import_id: UUID, v: investing.InvestmentsView) -> ImportInvestmentsOut:
    return ImportInvestmentsOut(
        import_id=import_id,
        accounts=[
            ImportInvestmentAccountOut(
                key=a.key, registered_plan=a.registered_plan, cash=MoneyOut.maybe(a.cash)
            )
            for a in v.accounts
        ],
        rows=[
            ImportActivityOut(
                index=r.index,
                activity=r.activity,  # type: ignore[arg-type] - Activity values
                enters_ledger=r.enters_ledger,
                from_outside=r.outside,
            )
            for r in v.rows
        ],
        positions=[
            ImportPositionOut(
                account=p.account_key,
                name=p.name,
                symbol=p.symbol,
                units=_plain(p.units),
                price=_plain(p.price),
                value=MoneyOut.maybe(p.value),
                as_of=p.as_of,
                book_cost=MoneyOut.maybe(p.book_cost),
                flagged=flagged,
            )
            for p, flagged in v.positions
        ],
        gics=[
            ImportGicOut(
                account=g.account_key,
                name=g.name,
                principal=MoneyOut.of(g.principal),
                rate_percent=_plain(g.rate_pct),
                issued_on=g.issued_on,
                matures_on=g.matures_on,
                compounding=g.compounding,
                payout=g.payout,
                redeemable=g.redeemable,
                maturity_value=MoneyOut.maybe(g.maturity_value),
                flagged=flagged,
            )
            for g, flagged in v.gics
        ],
        positions_kept=v.kept,
    )


class _UploadFingerprint(BaseModel):
    """What the idempotency fingerprint covers for an upload: never a hash of the file (a plain
    hash could confirm a file from a database dump)."""

    bytes: int
    captured_via: str


# ------------------------------------------------------------------------------------ imports


@router.post(
    "/documents",
    operation_id="uploadStatement",
    response_model=ImportOut,
    status_code=status.HTTP_202_ACCEPTED,
    responses={**ERRORS, 413: {"description": "Over 20 MB"}, 503: {"description": "No worker"}},
)
async def upload_statement(  # noqa: PLR0913, PLR0917 - FastAPI dependencies and form fields
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    file: Annotated[UploadFile, File(description="CSV, OFX, QFX, QIF or PDF statement")],
    captured_via: Annotated[Literal["upload", "share_sheet", "console"], Form()] = "upload",
    person_id: Annotated[UUID | None, Form()] = None,
    account_id: Annotated[
        UUID | None, Form(description="Pre-select this account (Import a statement instead)")
    ] = None,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Upload a statement. It is parsed in the background: poll `GET /v1/imports/{id}`."""
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise _problem("too_large", "statements are at most 20 MB", 413)
    bound = _bound(ws, session, principal)
    fingerprint = _UploadFingerprint(bytes=len(data), captured_via=captured_via)

    async def handler() -> ImportOut:
        batch = await imports.upload(
            bound,
            bound.household_id,
            data,
            actor=_actor(principal),
            captured_via=captured_via,
            person_id=person_id,
            account_hint=account_id,
        )
        return ImportOut.of(batch)

    return await _write(session, request, principal, idempotency_key, fingerprint, handler, ws, 202)


@router.get("/imports", operation_id="listImports", responses=ERRORS)
async def list_imports(session: Session, principal: Caller, ws: Ws) -> ImportList:
    _require(principal, Permission.HOUSEHOLD_READ)
    bound = _bound(ws, session, principal)
    return ImportList(
        imports=[ImportOut.of(b) for b in await imports.recent(bound, bound.household_id)]
    )


@router.get("/imports/{import_id}", operation_id="getImport", responses=ERRORS)
async def get_import(
    import_id: UUID,
    session: Session,
    principal: Caller,
    ws: Ws,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=ROWS_MAX)] = 100,
) -> ImportDetailOut:
    """The preview: accounts found and their targets, rows, checks, questions to answer."""
    _require(principal, Permission.HOUSEHOLD_READ)
    bound = _bound(ws, session, principal)
    try:
        p = await imports.preview(bound, bound.household_id, import_id)
    except imports.ImportFlowError as exc:
        raise _http(exc) from None
    return detail_out(p, offset, limit)


@router.get(
    "/imports/{import_id}/investments", operation_id="getImportInvestments", responses=ERRORS
)
async def get_import_investments(
    import_id: UUID, session: Session, principal: Caller, ws: Ws
) -> ImportInvestmentsOut:
    """What an investment statement or GIC confirmation adds to the preview. Its own resource,
    because installed apps decode the preview strictly. Empty lists for any other statement."""
    _require(principal, Permission.HOUSEHOLD_READ)
    bound = _bound(ws, session, principal)
    try:
        return investments_out(
            import_id, await imports.investments(bound, bound.household_id, import_id)
        )
    except imports.ImportFlowError as exc:
        raise _http(exc) from None


@router.patch(
    "/imports/{import_id}", operation_id="answerImport", response_model=ImportOut, responses=ERRORS
)
async def answer_import(
    import_id: UUID,
    body: ImportAnswers,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Answer the preview's questions: date format, column mapping, account targets."""
    bound = _bound(ws, session, principal)

    async def handler() -> ImportOut:
        try:
            batch = await imports.answer(
                bound,
                bound.household_id,
                import_id,
                imports.Answers(
                    date_format=body.date_format,
                    mapping=body.mapping,
                    save_mapping=body.save_mapping,
                    currency=body.currency,
                    targets=body.targets,
                    institution_id=body.institution_id,
                    person_id=body.person_id,
                    outside_rows=body.outside_rows,
                ),
                actor=_actor(principal),
            )
        except StatementError as exc:
            raise imports.ImportFlowError(exc.code) from None
        return ImportOut.of(batch)

    return await _write(session, request, principal, idempotency_key, body, handler, ws)


@router.post(
    "/imports/{import_id}/undo",
    operation_id="undoImport",
    response_model=ImportOut,
    responses=ERRORS,
)
async def undo_import(
    import_id: UUID,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Void what the import brought in, while none of it has a note, split or transfer link."""
    bound = _bound(ws, session, principal)

    async def handler() -> ImportOut:
        return ImportOut.of(
            await imports.undo(bound, bound.household_id, import_id, actor=_actor(principal))
        )

    return await _write(session, request, principal, idempotency_key, None, handler, ws)


@router.post(
    "/imports/{import_id}/discard",
    operation_id="discardImport",
    response_model=ImportOut,
    responses=ERRORS,
)
async def discard_import(
    import_id: UUID,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Drop an import that was not committed (the stored file stays until you delete it)."""
    bound = _bound(ws, session, principal)

    async def handler() -> ImportOut:
        return ImportOut.of(
            await imports.discard(bound, bound.household_id, import_id, actor=_actor(principal))
        )

    return await _write(session, request, principal, idempotency_key, None, handler, ws)


@router.post(
    "/imports/{import_id}/commit",
    operation_id="commitImport",
    response_model=ImportOut,
    responses=ERRORS,
)
async def commit_import(
    import_id: UUID,
    body: CommitIn,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Commit the preview: the worker then applies it like any sync."""
    bound = _bound(ws, session, principal)

    async def handler() -> ImportOut:
        batch = await imports.commit(
            bound,
            bound.household_id,
            import_id,
            actor=_actor(principal),
            force=body.force,
            names=body.names,
            include_positions=body.include_positions,
        )
        return ImportOut.of(batch)

    return await _write(session, request, principal, idempotency_key, body, handler, ws)


@router.post(
    "/imports/{import_id}/extract-with-claude",
    operation_id="extractImportWithClaude",
    response_model=ImportOut,
    responses=ERRORS,
)
async def extract_with_claude(
    import_id: UUID,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Your consent, for this one file, to send it to Claude (Anthropic) to read."""
    bound = _bound(ws, session, principal)

    async def handler() -> ImportOut:
        batch = await imports.request_claude(
            bound, bound.household_id, import_id, actor=_actor(principal), tools=claude_limits()
        )
        return ImportOut.of(batch)

    return await _write(session, request, principal, idempotency_key, None, handler, ws)


@router.delete(
    "/documents/{document_id}",
    operation_id="deleteDocument",
    response_model=DocumentDeleteOut,
    responses=ERRORS,
)
async def delete_document(
    document_id: UUID,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Delete a stored statement file. Transactions already committed from it stay."""
    bound = _bound(ws, session, principal)

    async def handler() -> DocumentDeleteOut:
        n = await imports.delete_document(
            bound, bound.household_id, document_id, actor=_actor(principal)
        )
        return DocumentDeleteOut(document_id=document_id, discarded_imports=n)

    return await _write(session, request, principal, idempotency_key, None, handler, ws)


# ------------------------------------------------------------------------------------ manual


@router.post(
    "/accounts",
    operation_id="createManualAccount",
    response_model=AccountOut,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
)
async def create_manual_account(
    body: ManualAccountIn,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """A manual account of any kind (FR-005), with an optional opening balance."""
    bound = _bound(ws, session, principal)
    if body.currency not in DEFAULT_CURRENCIES:
        raise _problem("invalid_input", "unknown currency", 422)

    async def handler() -> AccountOut:
        account_id = await entries.create_account(
            bound,
            bound.household_id,
            entries.ManualAccount(
                name=body.name,
                kind=body.kind,
                currency=body.currency,
                subtype=body.subtype,
                institution_id=body.institution_id,
                owners=[(o.person_id, o.share_bps) for o in body.owners],
                visibility=body.visibility,
                opened_on=body.opened_on,
                opening_balance=body.opening_balance.money() if body.opening_balance else None,
                opening_on=body.opening_on,
            ),
            actor=_actor(principal),
        )
        view, _, _ = await health.account_detail(bound, bound.household_id, account_id)
        return AccountOut.of(view)

    return await _write(session, request, principal, idempotency_key, body, handler, ws, 201)


@router.post(
    "/accounts/{account_id}/balances",
    operation_id="addManualBalance",
    response_model=BalanceOut,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
)
async def add_manual_balance(
    account_id: UUID,
    body: BalanceIn,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """A dated balance snapshot. Another for the same day is a correction; both are kept."""
    bound = _bound(ws, session, principal)

    async def handler() -> BalanceOut:
        amount = body.amount.money()
        await entries.add_balance(
            bound, bound.household_id, account_id, amount, body.on, actor=_actor(principal)
        )
        return BalanceOut(account_id=account_id, on=body.on, amount=MoneyOut.of(amount))

    return await _write(session, request, principal, idempotency_key, body, handler, ws, 201)


@router.post(
    "/accounts/{account_id}/transactions",
    operation_id="addManualTransaction",
    response_model=ManualTxnOut,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
)
async def add_manual_transaction(
    account_id: UUID,
    body: ManualTxnIn,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """A manual transaction. It meets imported or synced rows in duplicate review (FR-007)."""
    bound = _bound(ws, session, principal)

    async def handler() -> ManualTxnOut:
        txn_id, held = await entries.add_transaction(
            bound,
            bound.household_id,
            entries.ManualTxn(
                account_id, body.posted_on, body.amount.money(), body.description, body.kind
            ),
            actor=_actor(principal),
        )
        return ManualTxnOut(id=txn_id, account_id=account_id, suspected_duplicates=held)

    return await _write(session, request, principal, idempotency_key, body, handler, ws, 201)


@router.post(
    "/transactions/{txn_id}/correct",
    operation_id="correctManualTransaction",
    response_model=ManualTxnOut,
    responses=ERRORS,
)
async def correct_manual_transaction(
    txn_id: UUID,
    body: CorrectTxnIn,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Correct a manual transaction: a new row supersedes it (nothing is overwritten)."""
    bound = _bound(ws, session, principal)

    async def handler() -> ManualTxnOut:
        new_id = await entries.correct_transaction(
            bound,
            bound.household_id,
            txn_id,
            entries.ManualTxn(
                body.account_id,
                body.posted_on,
                body.amount.money(),
                body.description,
                body.kind,
            ),
            actor=_actor(principal),
        )
        return ManualTxnOut(id=new_id, account_id=body.account_id, suspected_duplicates=0)

    return await _write(session, request, principal, idempotency_key, body, handler, ws)


@router.post(
    "/transactions/{txn_id}/void",
    operation_id="voidManualTransaction",
    response_model=VoidOut,
    responses=ERRORS,
)
async def void_manual_transaction(
    txn_id: UUID,
    request: Request,
    session: Session,
    principal: Caller,
    ws: Ws,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Remove a manual transaction: it is voided and kept, never deleted."""
    bound = _bound(ws, session, principal)

    async def handler() -> VoidOut:
        await entries.void_transaction(bound, bound.household_id, txn_id, actor=_actor(principal))
        return VoidOut(id=txn_id, voided=True)

    return await _write(session, request, principal, idempotency_key, None, handler, ws)
