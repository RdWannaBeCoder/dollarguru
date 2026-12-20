"""GET /v1/sync: the app's change feed for its offline cache (docs/specs/M0.7.md §3).

Row shapes are explicit models so the generated Swift client gets real types. Money-like values
(rates) are decimal strings (CLAUDE.md #1).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.application.sync import sync_page
from dollarguru.contexts.platform.domain.sync import (
    DEFAULT_LIMIT,
    MAX_CURSOR_LENGTH,
    MAX_LIMIT,
    SYNC_SCHEMA,
    SyncCursor,
    SyncCursorError,
    SyncResetRequiredError,
    entities_for,
)
from dollarguru.contexts.platform.infrastructure.sync_store import SqlSyncStore
from dollarguru.db.web import household_session
from dollarguru.entrypoints.http.auth import AUTH_ERRORS
from dollarguru.entrypoints.http.schemas import Problem

router = APIRouter(prefix="/v1", tags=["sync"], responses=AUTH_ERRORS)

type Session = Annotated[AsyncSession, Depends(household_session)]


class _Row(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SyncCurrency(_Row):
    code: str
    name: str
    minor_units: int


class SyncInstitution(_Row):
    id: UUID
    key: str
    name: str
    kind: str
    country: str
    website: str | None
    routing: list[str]


class SyncCategory(_Row):
    id: UUID
    key: str | None
    name: str
    group: str
    parent_id: UUID | None
    tax_hint: str | None
    system: bool
    archived: bool


class SyncFxRate(_Row):
    base: str
    quote: str
    as_of: date
    rate: str
    source: str
    source_ref: str
    fetched_at: datetime


class SyncHousehold(_Row):
    id: UUID
    name: str
    base_currency: str
    home_jurisdiction: str
    created_at: datetime


class SyncPerson(_Row):
    id: UUID
    display_name: str
    birth_date: date | None
    relationship: str
    is_tax_filer: bool
    user_id: UUID | None


class SyncMembership(_Row):
    user_id: UUID
    household_id: UUID
    role: str
    created_at: datetime


class SyncAccount(_Row):
    id: UUID
    name: str
    nickname: str | None
    kind: str
    subtype: str | None
    registered_plan: str | None
    currency: str
    jurisdiction: str
    institution_id: UUID | None
    visibility: str
    is_business: bool
    opened_on: date | None
    closed_on: date | None
    status: str


class SyncAccountOwnership(_Row):
    account_id: UUID
    person_id: UUID
    share_bps: int


class SyncConsent(_Row):
    id: UUID
    person_id: UUID | None
    kind: str
    scope: dict[str, Any]
    granted_at: datetime
    revoked_at: datetime | None


class SyncMoney(_Row):
    """Money as a decimal string in major units, never a JSON number (docs/02 §5)."""

    amount: str
    currency: str


class SyncInstitutionNotice(_Row):
    id: UUID
    institution_id: UUID
    severity: str
    title: str
    body: str
    starts_at: datetime
    ends_at: datetime | None


class SyncConnection(_Row):
    id: UUID
    institution_id: UUID | None
    person_id: UUID | None
    adapter: str
    display_name: str | None
    status: str
    status_since: datetime
    last_success_at: datetime | None
    last_error_code: str | None
    next_sync_at: datetime | None
    created_at: datetime


class SyncProviderAccountLink(_Row):
    connection_id: UUID
    external_account_id: str
    account_id: UUID
    mask: str | None
    name: str | None
    history_from: date | None
    first_seen_at: datetime
    unlinked_at: datetime | None
    invert_amounts: bool


class SyncSyncRun(_Row):
    id: UUID
    connection_id: UUID
    trigger: str
    started_at: datetime
    finished_at: datetime | None
    outcome: str | None
    error_code: str | None
    counts: dict[str, int]


class SyncTxn(_Row):
    id: UUID
    account_id: UUID
    connection_id: UUID | None
    posted_on: date | None
    authorized_at: datetime | None
    pending: bool
    amount: SyncMoney
    original_amount: SyncMoney | None
    fx_rate: str | None
    description: str
    description_raw: str
    merchant_id: UUID | None
    kind: str
    source: str
    certainty: str
    observed_at: datetime
    superseded_by: UUID | None


class SyncBalanceObservation(_Row):
    id: UUID
    account_id: UUID
    as_of: datetime
    current: SyncMoney
    available: SyncMoney | None
    limit: SyncMoney | None
    source: str
    certainty: str


class SyncTxnDuplicateReview(_Row):
    id: UUID
    txn_id: UUID
    duplicate_of_txn_id: UUID
    score: str
    status: str
    decided_at: datetime | None


class SyncDataQualityFinding(_Row):
    id: UUID
    account_id: UUID
    check: str
    detail: dict[str, Any]
    status: str
    fixable: bool
    first_seen_at: datetime
    last_seen_at: datetime
    resolved_at: datetime | None


class SyncLinkSuggestion(_Row):
    id: UUID
    connection_id: UUID
    external_account_id: str
    new_account_id: UUID
    candidate_account_id: UUID
    status: str
    created_at: datetime


class SyncChanges(_Row):
    """Current rows that changed, by entity, parents before children. Apply as upserts."""

    currency: list[SyncCurrency] = []
    institution: list[SyncInstitution] = []
    institution_notice: list[SyncInstitutionNotice] = []
    category: list[SyncCategory] = []
    fx_rate: list[SyncFxRate] = []
    household: list[SyncHousehold] = []
    person: list[SyncPerson] = []
    membership: list[SyncMembership] = []
    account: list[SyncAccount] = []
    account_ownership: list[SyncAccountOwnership] = []
    consent: list[SyncConsent] = []
    connection: list[SyncConnection] = []
    provider_account_link: list[SyncProviderAccountLink] = []
    sync_run: list[SyncSyncRun] = []
    txn: list[SyncTxn] = []
    balance_observation: list[SyncBalanceObservation] = []
    txn_duplicate_review: list[SyncTxnDuplicateReview] = []
    data_quality_finding: list[SyncDataQualityFinding] = []
    link_suggestion: list[SyncLinkSuggestion] = []


class SyncKey(_Row):
    """The key of a deleted row: only the entity's key columns are set (as strings)."""

    id: str | None = None
    code: str | None = None
    user_id: str | None = None
    household_id: str | None = None
    account_id: str | None = None
    person_id: str | None = None
    base: str | None = None
    quote: str | None = None
    as_of: str | None = None
    source: str | None = None
    connection_id: str | None = None
    external_account_id: str | None = None


class SyncDeletes(_Row):
    """Keys of rows that no longer exist (or are no longer visible), by entity."""

    currency: list[SyncKey] = []
    institution: list[SyncKey] = []
    category: list[SyncKey] = []
    fx_rate: list[SyncKey] = []
    household: list[SyncKey] = []
    person: list[SyncKey] = []
    membership: list[SyncKey] = []
    account: list[SyncKey] = []
    account_ownership: list[SyncKey] = []
    consent: list[SyncKey] = []
    institution_notice: list[SyncKey] = []
    connection: list[SyncKey] = []
    provider_account_link: list[SyncKey] = []
    sync_run: list[SyncKey] = []
    txn: list[SyncKey] = []
    balance_observation: list[SyncKey] = []
    txn_duplicate_review: list[SyncKey] = []
    data_quality_finding: list[SyncKey] = []
    link_suggestion: list[SyncKey] = []


class SyncResponse(_Row):
    cursor: str
    has_more: bool
    schema_version: int
    changes: SyncChanges
    deletes: SyncDeletes


@router.get(
    "/sync",
    operation_id="sync",
    response_model=SyncResponse,
    responses={
        400: {"model": Problem, "description": "The cursor was not issued by this server"},
        409: {
            "model": Problem,
            "description": "household_required: this user has no household yet (create one with "
            "createHousehold) or has several and must select one",
        },
        410: {
            "model": Problem,
            "description": "The cursor can no longer be continued (server restored, schema "
            "changed): drop the local cache and sync again without a cursor",
        },
    },
)
async def sync(
    session: Session,
    since: Annotated[str | None, Query(max_length=MAX_CURSOR_LENGTH)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    schema: Annotated[
        int,
        Query(
            ge=1,
            le=SYNC_SCHEMA,
            description="The sync schema this client decodes; entities added later are "
            "left out. 1 = M0.7 (default), 2 = M1.1 (connections, transactions, balances).",
        ),
    ] = 1,
) -> JSONResponse:
    """Changes for the current household and shared reference data since `since`.

    Without `since`, a full snapshot (paged). Keep calling with the returned cursor while
    `has_more` is true; store the cursor only together with the page it came with. A cursor
    belongs to the schema it was issued for: asking for another schema answers 410."""
    try:
        cursor = SyncCursor.decode(since) if since is not None else None
    except SyncCursorError as exc:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, {"code": "bad_cursor", "message": "unknown cursor"}
        ) from exc
    try:
        page = await sync_page(SqlSyncStore(session), cursor, limit, schema)
    except SyncResetRequiredError as exc:
        raise HTTPException(
            status.HTTP_410_GONE,
            {"code": "sync_reset_required", "message": "drop the cache and sync from scratch"},
        ) from exc
    body = SyncResponse(
        cursor=page.cursor,
        has_more=page.has_more,
        schema_version=schema,
        changes=SyncChanges.model_validate(page.changes),
        deletes=SyncDeletes.model_validate(page.deletes),
    )
    # Only the requested schema's entity keys: an older app's decoder rejects unknown keys.
    keep = set(entities_for(schema))
    later = {"changes": _later(SyncChanges, keep), "deletes": _later(SyncDeletes, keep)}
    return JSONResponse(body.model_dump(mode="json", exclude=later))


def _later(model: type[BaseModel], keep: set[str]) -> set[str]:
    return {name for name in model.model_fields if name not in keep}
