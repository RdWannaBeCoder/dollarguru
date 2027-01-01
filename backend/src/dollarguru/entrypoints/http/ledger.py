"""Transactions, review, transfers, rules, categories and the activity log
(docs/specs/M1.8.md §4).

Reads need `household.read`; writes need `transactions.edit` (owners and adults). Every write
honours `Idempotency-Key`, runs in one household transaction, and leaves one line in the
activity log. Money is a decimal string.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.identity.domain.roles import Permission
from dollarguru.contexts.ledger.application import (
    edits,
    pairing,
    review,
    rulebook,
    search,
    taxonomy,
)
from dollarguru.contexts.ledger.application.accounts import (
    InvalidInputError,
    LedgerError,
    NotFoundError,
)
from dollarguru.contexts.ledger.application.classification import CategoryRow
from dollarguru.contexts.ledger.application.desk import Categories, Desk, LoggedEdit, log
from dollarguru.contexts.ledger.application.versions import Split
from dollarguru.contexts.ledger.infrastructure.search_store import SqlSearchStore
from dollarguru.db.web import Principal, household_principal, household_session
from dollarguru.entrypoints.connectivity import SqlWorkspace
from dollarguru.entrypoints.http.connectivity import (
    ERRORS,
    MoneyOut,
    _actor,
    _require,
    workspace,
)
from dollarguru.entrypoints.http.idempotent import IdempotencyKey, respond_once
from dollarguru.entrypoints.http.imports import MoneyIn
from dollarguru.entrypoints.ledger import desk as make_desk

router = APIRouter(prefix="/v1", tags=["ledger"])

type Session = Annotated[AsyncSession, Depends(household_session)]
type Caller = Annotated[Principal, Depends(household_principal)]
type Ws = Annotated[SqlWorkspace, Depends(workspace)]
type Tag = Annotated[str, StringConstraints(min_length=1, max_length=edits.MAX_TAG)]
type Size = Annotated[str, StringConstraints(pattern=r"^\d{1,13}(\.\d{1,4})?$")]
type Direction = Literal["in", "out"]
type Step = Literal[
    "person", "transfer", "rule", "wording", "merchant", "provider", "claude", "none"
]


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ───────────── transactions


class CategoryRefOut(_Out):
    id: UUID
    key: str | None = Field(description="null for the household's own categories")
    name: str
    group: str

    @classmethod
    def of(cls, c: search.CategoryRef) -> CategoryRefOut:
        return cls(id=c.category_id, key=c.key, name=c.name, group=c.group)


class LedgerTxnOut(_Out):
    id: UUID
    account_id: UUID
    posted_on: date | None
    authorized_at: datetime | None
    pending: bool
    amount: MoneyOut
    description: str
    merchant_key: str | None
    merchant_name: str | None
    kind: str
    source: str
    version: int = Field(description="Send as `expected_version` with an edit")
    category: CategoryRefOut | None = Field(description="Of the largest split")
    split_count: int
    step: Step | None = Field(description="What decided the category")
    estimate: bool = Field(description="Plaid's or Claude's word, not a rule or a person")
    needs_review: bool
    tags: list[str]
    note: str | None
    excluded: bool
    business: bool
    transfer_id: UUID | None

    @classmethod
    def of(cls, t: search.FoundTxn) -> LedgerTxnOut:
        return cls(
            id=t.txn_id,
            account_id=t.account_id,
            posted_on=t.posted_on,
            authorized_at=t.authorized_at,
            pending=t.posted_on is None,
            amount=MoneyOut.of(t.amount),
            description=t.description,
            merchant_key=t.merchant_key,
            merchant_name=t.merchant_name,
            kind=t.kind,
            source=t.source,
            version=t.version,
            category=CategoryRefOut.of(t.category) if t.category else None,
            split_count=t.splits,
            step=t.step,  # type: ignore[arg-type] - the table's check constraint
            estimate=t.estimate,
            needs_review=t.needs_review,
            tags=list(t.tags),
            note=t.note,
            excluded=t.excluded,
            business=t.business,
            transfer_id=t.transfer_id,
        )


class LedgerTxnPage(_Out):
    transactions: list[LedgerTxnOut]
    next_cursor: str | None = Field(description="Pass as `before` for the next (older) page")


class SplitOut(_Out):
    category: CategoryRefOut
    amount: MoneyOut
    memo: str | None


class TransferSideOut(_Out):
    transfer_id: UUID
    status: Literal["linked", "suggested"]
    other: LedgerTxnOut
    fx_rate: str | None = Field(description="Received per unit sent, for two currencies")
    by_hand: bool


class LedgerTxnDetail(_Out):
    transaction: LedgerTxnOut
    why: str = Field(description="Why this category, in one sentence")
    splits: list[SplitOut]
    transfers: list[TransferSideOut]
    similar_count: int = Field(description="Others of this merchant nobody decided by hand")

    @classmethod
    def of(cls, d: search.Detail) -> LedgerTxnDetail:
        return cls(
            transaction=LedgerTxnOut.of(d.txn),
            why=d.why,
            splits=[
                SplitOut(
                    category=CategoryRefOut.of(s.category),
                    amount=MoneyOut.of(s.amount),
                    memo=s.memo,
                )
                for s in d.splits
            ],
            transfers=[
                TransferSideOut(
                    transfer_id=x.link_id,
                    status=x.status,  # type: ignore[arg-type]
                    other=LedgerTxnOut.of(x.other),
                    fx_rate=str(x.fx_rate) if x.fx_rate is not None else None,
                    by_hand=x.by_hand,
                )
                for x in d.links
            ],
            similar_count=d.similar,
        )


class TxnVersionOut(_Out):
    version: int
    at: datetime
    by: str | None = Field(description="The member's name; null when DollarGuru decided")
    step: Step
    why: str
    categories: list[CategoryRefOut]
    tags: list[str]
    note: str | None
    excluded: bool
    business: bool
    needs_review: bool
    edit_id: UUID | None


class TxnHistory(_Out):
    versions: list[TxnVersionOut]


class SplitIn(_In):
    category_id: UUID
    amount: MoneyIn
    memo: str | None = Field(default=None, max_length=200)


class TxnEditIn(_In):
    """Fields left out stay as they are."""

    expected_version: int = Field(ge=0)
    category_id: UUID | None = None
    splits: list[SplitIn] | None = Field(default=None, max_length=edits.MAX_SPLITS)
    tags: list[Tag] | None = Field(default=None, max_length=edits.MAX_TAGS)
    note: str | None = Field(default=None, max_length=edits.MAX_NOTE, description='"" removes it')
    excluded: bool | None = None
    business: bool | None = None


class TxnEditOut(_Out):
    edit_id: UUID | None = Field(description="null when nothing was different")
    transaction: LedgerTxnDetail


class BulkEditIn(_In):
    """One category for the transactions listed, or for a merchant's undecided ones."""

    category_id: UUID
    transaction_ids: list[UUID] = Field(default_factory=list[UUID], max_length=500)
    merchant_key: str | None = Field(default=None, max_length=200)


class EditResultOut(_Out):
    edit_id: UUID | None = Field(description="Undo with POST /v1/edits/{id}/undo")
    changed: int
    skipped: int

    @classmethod
    def of(cls, r: edits.EditResult) -> EditResultOut:
        return cls(edit_id=r.edit_id, changed=r.changed, skipped=r.skipped)


# ───────────── review


class ReviewTxnOut(_Out):
    id: UUID
    account_id: UUID
    day: date | None
    amount: MoneyOut
    description: str

    @classmethod
    def of(cls, t: review.ReviewTxn) -> ReviewTxnOut:
        return cls(
            id=t.txn_id,
            account_id=t.account_id,
            day=t.day,
            amount=MoneyOut.of(t.amount),
            description=t.description,
        )


class CandidateOut(_Out):
    transfer_id: UUID
    other: ReviewTxnOut


class ReviewCardOut(_Out):
    kind: Literal["suggestion", "uncategorized", "check", "transfer"]
    title: str
    merchant_key: str | None
    direction: Direction
    count: int
    total: MoneyOut
    category_id: UUID | None = Field(description="Suggested or set now; null: nothing yet")
    transaction_ids: list[UUID] = Field(description="Send these back with the decision")
    samples: list[ReviewTxnOut]
    candidates: list[CandidateOut] = Field(description="Possible other sides of a transfer")

    @classmethod
    def of(cls, c: review.Card) -> ReviewCardOut:
        return cls(
            kind=c.kind,  # type: ignore[arg-type]
            title=c.title,
            merchant_key=c.merchant_key,
            direction=c.direction,  # type: ignore[arg-type]
            count=c.count,
            total=MoneyOut.of(c.total),
            category_id=c.category_id,
            transaction_ids=list(c.txn_ids),
            samples=[ReviewTxnOut.of(t) for t in c.samples],
            candidates=[
                CandidateOut(transfer_id=x.link_id, other=ReviewTxnOut.of(x.other))
                for x in c.candidates
            ],
        )


class ReviewQueue(_Out):
    cards: list[ReviewCardOut]
    transaction_count: int


class ReviewDecisionIn(_In):
    transaction_ids: list[UUID] = Field(min_length=1, max_length=500)
    category_id: UUID
    always: bool = Field(default=False, description="Also make a rule for this merchant")


class ReviewDecisionOut(_Out):
    edit_id: UUID | None
    changed: int
    rule_id: UUID | None


# ───────────── transfers


class TransferIn(_In):
    out_transaction_id: UUID
    in_transaction_id: UUID


class TransferOut(_Out):
    transfer_id: UUID
    edit_id: UUID


# ───────────── rules


class DescriptionMatch(_In):
    op: Literal["contains", "starts_with", "equals"]
    value: str = Field(min_length=1, max_length=200)


class AmountRange(_In):
    """Sizes without a sign, in the transaction's own currency."""

    min: Size | None = None
    max: Size | None = None


class DayRange(_In):
    from_: int = Field(alias="from", ge=1, le=31)
    to: int = Field(ge=1, le=31)


class RuleConditions(_In):
    """All of them must match."""

    merchant_key: str | None = Field(default=None, max_length=200)
    description: DescriptionMatch | None = None
    amount: AmountRange | None = None
    account_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=50)
    direction: Direction | None = None
    day_of_month: DayRange | None = None


class RuleActions(_In):
    category_id: UUID | None = None
    add_tags: list[Tag] | None = Field(default=None, min_length=1, max_length=edits.MAX_TAGS)
    transfer: bool = False
    exclude: bool = False
    business: bool = False


_CONDITION_NAMES = {"merchant_key": "merchant", "account_ids": "accounts"}


def _stored_conditions(c: RuleConditions) -> dict[str, object]:
    """The JSON the rules engine reads (engines/rules.py)."""
    sent = c.model_dump(mode="json", by_alias=True, exclude_none=True)
    return {_CONDITION_NAMES.get(k, k): v for k, v in sent.items()}


def _shown_conditions(stored: Mapping[str, object]) -> RuleConditions:
    names = {v: k for k, v in _CONDITION_NAMES.items()}
    return RuleConditions.model_validate({names.get(k, k): v for k, v in stored.items()})


def _stored_actions(a: RuleActions, categories: Categories) -> dict[str, object]:
    out: dict[str, object] = {k: True for k in ("transfer", "exclude", "business") if getattr(a, k)}
    if a.category_id is not None:
        out["set_category"] = categories.usable(a.category_id).ref
    if a.add_tags:
        out["add_tags"] = list(edits.clean_tags(a.add_tags))
    return out


def _shown_actions(stored: Mapping[str, object], categories: Categories) -> RuleActions:
    found = categories.by_ref.get(str(stored.get("set_category")))
    rest = {k: v for k, v in stored.items() if k != "set_category"}
    return RuleActions.model_validate({**rest, "category_id": found.category_id if found else None})


class RuleOut(_Out):
    id: UUID
    name: str | None
    summary: str = Field(description="The rule in one readable line")
    conditions: RuleConditions
    actions: RuleActions
    origin: Literal["user", "learned", "agent_suggested"]
    status: Literal["proposed", "active", "disabled", "dismissed"]
    usable: bool = Field(description="false: its category no longer exists, so it is skipped")
    applies_since: datetime | None = Field(description="null: past transactions too")
    hits: int
    last_hit_at: datetime | None

    @classmethod
    def of(cls, v: rulebook.RuleView, categories: Categories) -> RuleOut:
        r = v.rule
        try:
            conditions = _shown_conditions(r.conditions)
            actions = _shown_actions(r.actions, categories)
        except ValidationError:  # written by something newer or broken; `usable` is false
            conditions, actions = RuleConditions(), RuleActions()
        return cls(
            id=r.rule_id,
            name=r.name,
            summary=v.summary,
            conditions=conditions,
            actions=actions,
            origin=r.origin,  # type: ignore[arg-type]
            status=r.status,  # type: ignore[arg-type]
            usable=v.usable,
            applies_since=r.applies_since,
            hits=r.hits,
            last_hit_at=r.last_hit_at,
        )


class RuleList(_Out):
    rules: list[RuleOut] = Field(description="In the order they are tried; proposals included")


class RuleIn(_In):
    name: str | None = Field(default=None, max_length=rulebook.MAX_NAME)
    conditions: RuleConditions
    actions: RuleActions
    apply_to_past: bool = False


class RuleUpdate(_In):
    """Fields left out stay as they are. `active` also accepts a proposal."""

    name: str | None = Field(default=None, max_length=rulebook.MAX_NAME, description='"" clears')
    conditions: RuleConditions | None = None
    actions: RuleActions | None = None
    status: Literal["active", "disabled", "dismissed"] | None = None
    apply_to_past: bool | None = None


class RuleOrderIn(_In):
    rule_ids: list[UUID] = Field(max_length=rulebook.MAX_RULES)


class RulePreviewIn(_In):
    conditions: RuleConditions
    actions: RuleActions


class PreviewRowOut(_Out):
    transaction: ReviewTxnOut
    changes: bool


class RulePreviewOut(_Out):
    matches: int
    changes: int
    decided_by_you: int = Field(description="Matches a person decided; a rule leaves them alone")
    samples: list[PreviewRowOut]


# ───────────── categories, activity, merchants


class OwnCategoryIn(_In):
    name: str = Field(min_length=1, max_length=taxonomy.MAX_NAME)
    parent_id: UUID | None = None
    group: Literal["income", "essential", "discretionary", "savings", "debt", "business"] | None = (
        Field(default=None, description="Required without a parent")
    )


class OwnCategoryUpdate(_In):
    name: str | None = Field(default=None, min_length=1, max_length=taxonomy.MAX_NAME)
    hidden: bool | None = None


class OwnCategoryOut(_Out):
    id: UUID
    name: str
    group: str
    parent_id: UUID | None
    hidden: bool

    @classmethod
    def of(cls, c: CategoryRow) -> OwnCategoryOut:
        return cls(
            id=c.category_id, name=c.name, group=c.group, parent_id=c.parent_id, hidden=c.archived
        )


class EditOut(_Out):
    id: UUID
    by: str | None
    action: str
    transactions: int
    at: datetime
    undone: bool
    can_undo: bool
    undoes: UUID | None

    @classmethod
    def of(cls, e: LoggedEdit) -> EditOut:
        count = e.detail.get("txns")
        return cls(
            id=e.edit_id,
            by=e.actor_name,
            action=e.action,
            transactions=count if isinstance(count, int) else 0,
            at=e.created_at,
            undone=e.undone,
            can_undo=edits.undoable(e),
            undoes=e.undoes,
        )


class EditLog(_Out):
    edits: list[EditOut]
    next_before: datetime | None
    next_before_id: UUID | None


class MerchantOut(_Out):
    key: str
    name: str
    count: int = Field(description="Your transactions; 0 for one only our list knows")
    category_id: UUID | None


class MerchantList(_Out):
    merchants: list[MerchantOut]


class AiExclusionIn(_In):
    excluded: bool


class AiExclusionOut(_Out):
    account_id: UUID
    excluded: bool


class AiExclusions(_Out):
    account_ids: list[UUID] = Field(description="Accounts kept out; every other one may be used")


# ───────────── plumbing


def problem(exc: LedgerError) -> HTTPException:
    return HTTPException(exc.status, {"code": exc.code, "message": str(exc)})


async def _read[T](principal: Principal, work: Awaitable[T]) -> T:
    try:
        return await work
    except LedgerError as exc:
        raise problem(exc) from None


class _Writer:
    """One write: permission, the desk, idempotency and error mapping."""

    def __init__(
        self,
        request: Request,
        session: Session,
        principal: Caller,
        ws: Ws,
        idempotency_key: IdempotencyKey = None,
    ) -> None:
        self.request, self.session, self.principal = request, session, principal
        self.key, self.now = idempotency_key, ws.clock.now()

    async def run(
        self,
        body: BaseModel | None,
        work: Callable[[Desk[SqlSearchStore]], Awaitable[BaseModel]],
        *,
        permission: Permission = Permission.TRANSACTIONS_EDIT,
        status_code: int = status.HTTP_200_OK,
    ) -> JSONResponse:
        _require(self.principal, permission)
        if self.principal.household_id is None:  # household_principal ensures it; never reached
            raise ValueError("principal has no household")
        desk = make_desk(
            self.session, self.principal.household_id, actor=_actor(self.principal), now=self.now
        )

        async def handler() -> BaseModel:
            try:
                return await work(desk)
            except LedgerError as exc:
                raise problem(exc) from None

        return await respond_once(
            self.session, self.request, self.principal, self.key, body, status_code, handler,
            self.now,
        )  # fmt: skip


type Writer = Annotated[_Writer, Depends(_Writer)]


def _reader(principal: Caller, session: Session) -> SqlSearchStore:
    _require(principal, Permission.HOUSEHOLD_READ)
    return SqlSearchStore(session)


type Reader = Annotated[SqlSearchStore, Depends(_reader)]


# ───────────── routes: transactions


@router.get("/transactions", operation_id="searchTransactions", responses=ERRORS)
async def search_transactions(  # noqa: PLR0913 - one parameter per filter
    *,
    store: Reader,
    principal: Caller,
    q: Annotated[str | None, Query(max_length=200, description="Words or an amount")] = None,
    first_day: Annotated[date | None, Query()] = None,
    last_day: Annotated[date | None, Query()] = None,
    amount_min: Annotated[Size | None, Query()] = None,
    amount_max: Annotated[Size | None, Query()] = None,
    direction: Annotated[Direction | None, Query()] = None,
    account_id: Annotated[list[UUID] | None, Query(max_length=50)] = None,
    category_id: Annotated[list[UUID] | None, Query(max_length=50)] = None,
    tag: Annotated[str | None, Query(max_length=edits.MAX_TAG)] = None,
    merchant_key: Annotated[str | None, Query(max_length=200)] = None,
    view: Annotated[Literal["all", "review", "income", "transfers"], Query()] = "all",
    before: Annotated[str | None, Query(max_length=60)] = None,
    limit: Annotated[int, Query(ge=1, le=search.PAGE_MAX)] = 50,
) -> LedgerTxnPage:
    """Every account, newest first with pending on top (FR-028). Filters combine with "and"."""
    flt = search.Filter(
        text=q,
        first_day=first_day,
        last_day=last_day,
        amount_min=Decimal(amount_min) if amount_min else None,
        amount_max=Decimal(amount_max) if amount_max else None,
        direction=direction,
        account_ids=tuple(account_id or ()),
        category_ids=tuple(category_id or ()),
        tag=tag,
        merchant_key=merchant_key,
        view=view,
    )
    rows, cursor = await _read(principal, search.find(store, flt, before=before, limit=limit))
    return LedgerTxnPage(transactions=[LedgerTxnOut.of(t) for t in rows], next_cursor=cursor)


@router.post(
    "/transactions/bulk-edits",
    operation_id="bulkEditTransactions",
    response_model=EditResultOut,
    responses=ERRORS,
)
async def bulk_edit(body: BulkEditIn, write: Writer) -> JSONResponse:
    """One action, one line in the activity log and one undo, however many rows it touches."""

    async def work(desk: Desk[SqlSearchStore]) -> EditResultOut:
        return EditResultOut.of(
            await edits.bulk_edit(
                desk,
                body.category_id,
                txn_ids=body.transaction_ids,
                merchant_key=body.merchant_key,
            )
        )

    return await write.run(body, work)


@router.get("/transactions/{transaction_id}", operation_id="getTransaction", responses=ERRORS)
async def get_transaction(
    transaction_id: UUID, store: Reader, principal: Caller
) -> LedgerTxnDetail:
    """Splits, why this category, the other side of a transfer, note and tags."""
    return LedgerTxnDetail.of(await _read(principal, search.detail(store, transaction_id)))


@router.get(
    "/transactions/{transaction_id}/history",
    operation_id="getTransactionHistory",
    responses=ERRORS,
)
async def get_history(transaction_id: UUID, store: Reader, principal: Caller) -> TxnHistory:
    """Every version, newest first; nothing is ever overwritten."""
    found = await _read(principal, search.history(store, transaction_id))
    return TxnHistory(
        versions=[
            TxnVersionOut(
                version=v.version,
                at=v.at,
                by=v.author_name,
                step=v.step,  # type: ignore[arg-type]
                why=why,
                categories=[CategoryRefOut.of(c) for c in v.categories],
                tags=list(v.tags),
                note=v.note,
                excluded=v.excluded,
                business=v.business,
                needs_review=v.needs_review,
                edit_id=v.edit_id,
            )
            for v, why in found
        ]
    )


async def change_from(
    desk: Desk[SqlSearchStore], transaction_id: UUID, body: TxnEditIn
) -> edits.Change:
    """The edit in minor units of the transaction's own currency."""
    splits: tuple[Split, ...] | None = None
    if body.splits is not None:
        rows = await desk.store.edit_rows([transaction_id])
        amounts = [s.amount.money() for s in body.splits]
        if rows and any(m.currency.code != rows[0].amount.currency.code for m in amounts):
            raise InvalidInputError("splits are in the transaction's own currency")
        splits = tuple(
            Split(s.category_id, m.amount_minor, memo=(s.memo or "").strip() or None)
            for s, m in zip(body.splits, amounts, strict=True)
        )
    return edits.Change(
        category_id=body.category_id,
        splits=splits,
        tags=tuple(body.tags) if body.tags is not None else None,
        note=body.note,
        excluded=body.excluded,
        business=body.business,
    )


@router.post(
    "/transactions/{transaction_id}/edits",
    operation_id="editTransaction",
    response_model=TxnEditOut,
    responses=ERRORS,
)
async def edit_transaction(transaction_id: UUID, body: TxnEditIn, write: Writer) -> JSONResponse:
    """Category or splits, tags, note, exclude, business. 409 `version_conflict` when the
    transaction changed since the caller read it."""

    async def work(desk: Desk[SqlSearchStore]) -> TxnEditOut:
        change = await change_from(desk, transaction_id, body)
        done = await edits.edit_transaction(
            desk, transaction_id, change, expected_version=body.expected_version
        )
        detail = await search.detail(desk.store, transaction_id)
        return TxnEditOut(edit_id=done.edit_id, transaction=LedgerTxnDetail.of(detail))

    return await write.run(body, work)


# ───────────── routes: review and transfers


@router.get("/review", operation_id="getReviewQueue", responses=ERRORS)
async def get_review(store: Reader, principal: Caller) -> ReviewQueue:
    """What nothing could decide for sure, grouped by merchant, biggest total first (FR-440)."""
    found = await _read(principal, review.queue(store))
    return ReviewQueue(
        cards=[ReviewCardOut.of(c) for c in found.cards], transaction_count=found.transactions
    )


@router.post(
    "/review/decisions",
    operation_id="decideReview",
    response_model=ReviewDecisionOut,
    responses=ERRORS,
)
async def decide_review(body: ReviewDecisionIn, write: Writer) -> JSONResponse:
    """Accept or change a card; `always` also makes the merchant's rule."""

    async def work(desk: Desk[SqlSearchStore]) -> ReviewDecisionOut:
        done, rule_id = await review.decide(
            desk, body.transaction_ids, body.category_id, always=body.always
        )
        return ReviewDecisionOut(edit_id=done.edit_id, changed=done.changed, rule_id=rule_id)

    return await write.run(body, work)


@router.post(
    "/transfers",
    operation_id="linkTransfer",
    response_model=TransferOut,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
)
async def link_transfer(body: TransferIn, write: Writer) -> JSONResponse:
    """Mark two existing transactions as the sides of one transfer. Moves no money."""

    async def work(desk: Desk[SqlSearchStore]) -> TransferOut:
        found, edit_id = await pairing.link(desk, body.out_transaction_id, body.in_transaction_id)
        return TransferOut(transfer_id=found.link_id, edit_id=edit_id)

    return await write.run(body, work, status_code=status.HTTP_201_CREATED)


@router.post(
    "/transfers/{transfer_id}/confirm",
    operation_id="confirmTransfer",
    response_model=TransferOut,
    responses=ERRORS,
)
async def confirm_transfer(transfer_id: UUID, write: Writer) -> JSONResponse:
    """Accept a suggested transfer."""

    async def work(desk: Desk[SqlSearchStore]) -> TransferOut:
        found, edit_id = await pairing.confirm(desk, transfer_id)
        return TransferOut(transfer_id=found.link_id, edit_id=edit_id)

    return await write.run(None, work)


@router.post(
    "/transfers/{transfer_id}/unlink",
    operation_id="unlinkTransfer",
    response_model=TransferOut,
    responses=ERRORS,
)
async def unlink_transfer(transfer_id: UUID, write: Writer) -> JSONResponse:
    """Not a transfer: this pair is never linked or suggested again."""

    async def work(desk: Desk[SqlSearchStore]) -> TransferOut:
        return TransferOut(transfer_id=transfer_id, edit_id=await pairing.unlink(desk, transfer_id))

    return await write.run(None, work)


# ───────────── routes: rules


async def _rules_out(store: SqlSearchStore, views: list[rulebook.RuleView]) -> RuleList:
    categories = await Categories.load(store)
    return RuleList(rules=[RuleOut.of(v, categories) for v in views])


@router.get("/rules", operation_id="listRules", responses=ERRORS)
async def list_rules(store: Reader) -> RuleList:
    """In the order they are tried: the first match wins."""
    return await _rules_out(store, await rulebook.listing(store))


@router.post(
    "/rules",
    operation_id="createRule",
    response_model=RuleOut,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
)
async def create_rule(body: RuleIn, write: Writer) -> JSONResponse:
    """A new rule is tried first."""

    async def work(desk: Desk[SqlSearchStore]) -> RuleOut:
        categories = await Categories.load(desk.store)
        view = await rulebook.create(
            desk,
            body.name,
            _stored_conditions(body.conditions),
            _stored_actions(body.actions, categories),
            past=body.apply_to_past,
        )
        return RuleOut.of(view, categories)

    return await write.run(body, work, status_code=status.HTTP_201_CREATED)


@router.post("/rules/preview", operation_id="previewRule", responses=ERRORS)
async def preview_rule(body: RulePreviewIn, store: Reader, principal: Caller) -> RulePreviewOut:
    """What the rule would do to past transactions if it were tried first. Changes nothing."""

    async def work() -> rulebook.Preview:
        categories = await Categories.load(store)
        return await rulebook.preview(
            store, _stored_conditions(body.conditions), _stored_actions(body.actions, categories)
        )

    found = await _read(principal, work())
    return RulePreviewOut(
        matches=found.matches,
        changes=found.changes,
        decided_by_you=found.decided_by_you,
        samples=[
            PreviewRowOut(
                transaction=ReviewTxnOut(
                    id=s.row.txn_id,
                    account_id=s.row.account_id,
                    day=s.row.day,
                    amount=MoneyOut.of(s.row.amount),
                    description=s.row.description,
                ),
                changes=s.changes,
            )
            for s in found.samples
        ],
    )


@router.put("/rules/order", operation_id="orderRules", response_model=RuleList, responses=ERRORS)
async def order_rules(body: RuleOrderIn, write: Writer) -> JSONResponse:
    """Every active and disabled rule, first match first."""

    async def work(desk: Desk[SqlSearchStore]) -> RuleList:
        return await _rules_out(desk.store, await rulebook.reorder(desk, body.rule_ids))

    return await write.run(body, work)


@router.patch(
    "/rules/{rule_id}", operation_id="updateRule", response_model=RuleOut, responses=ERRORS
)
async def update_rule(rule_id: UUID, body: RuleUpdate, write: Writer) -> JSONResponse:
    """Change, disable, or accept or dismiss a proposal."""

    async def work(desk: Desk[SqlSearchStore]) -> RuleOut:
        categories = await Categories.load(desk.store)
        view = await rulebook.update(
            desk,
            rule_id,
            rulebook.RulePatch(
                name=body.name,
                conditions=_stored_conditions(body.conditions) if body.conditions else None,
                actions=_stored_actions(body.actions, categories) if body.actions else None,
                status=body.status,
                past=body.apply_to_past,
            ),
        )
        return RuleOut.of(view, categories)

    return await write.run(body, work)


# ───────────── routes: own categories, activity, merchants, Claude opt-out


@router.post(
    "/categories",
    operation_id="createCategory",
    response_model=OwnCategoryOut,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
)
async def create_category(body: OwnCategoryIn, write: Writer) -> JSONResponse:
    async def work(desk: Desk[SqlSearchStore]) -> OwnCategoryOut:
        return OwnCategoryOut.of(
            await taxonomy.create(desk, body.name, parent_id=body.parent_id, group=body.group)
        )

    return await write.run(body, work, status_code=status.HTTP_201_CREATED)


@router.patch(
    "/categories/{category_id}",
    operation_id="updateCategory",
    response_model=OwnCategoryOut,
    responses=ERRORS,
)
async def update_category(
    category_id: UUID, body: OwnCategoryUpdate, write: Writer
) -> JSONResponse:
    """Rename or hide one of your own; transactions keep a hidden category."""

    async def work(desk: Desk[SqlSearchStore]) -> OwnCategoryOut:
        return OwnCategoryOut.of(
            await taxonomy.update(desk, category_id, name=body.name, hidden=body.hidden)
        )

    return await write.run(body, work)


@router.get("/edits", operation_id="listEdits", responses=ERRORS)
async def list_edits(
    store: Reader,
    before: Annotated[AwareDatetime | None, Query()] = None,
    before_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> EditLog:
    """Who changed what, newest first (FR-031)."""
    after = (before, before_id) if before is not None and before_id is not None else None
    rows = await store.edits(after, limit + 1)
    page, more = rows[:limit], len(rows) > limit
    return EditLog(
        edits=[EditOut.of(e) for e in page],
        next_before=page[-1].created_at if more else None,
        next_before_id=page[-1].edit_id if more else None,
    )


@router.post(
    "/edits/{edit_id}/undo",
    operation_id="undoEdit",
    response_model=EditResultOut,
    responses=ERRORS,
)
async def undo_edit(edit_id: UUID, write: Writer) -> JSONResponse:
    """Restore what each transaction had before; ones changed again since are skipped."""

    async def work(desk: Desk[SqlSearchStore]) -> EditResultOut:
        return EditResultOut.of(await edits.undo(desk, edit_id))

    return await write.run(None, work)


@router.get("/merchants", operation_id="searchMerchants", responses=ERRORS)
async def search_merchants(
    store: Reader,
    q: Annotated[str, Query(min_length=1, max_length=100)],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> MerchantList:
    """Autocomplete from your history, then our list."""
    return MerchantList(
        merchants=[
            MerchantOut(key=m.key, name=m.name, count=m.count, category_id=m.category_id)
            for m in await store.merchants(q.strip(), limit)
        ]
    )


@router.get("/ai-exclusions", operation_id="listAiExclusions", responses=ERRORS)
async def list_ai_exclusions(store: Reader) -> AiExclusions:
    """The accounts kept out of every request to Claude for categories."""
    return AiExclusions(account_ids=await store.ai_excluded())


@router.put(
    "/accounts/{account_id}/ai-exclusion",
    operation_id="setAccountAiExclusion",
    response_model=AiExclusionOut,
    responses=ERRORS,
)
async def set_ai_exclusion(account_id: UUID, body: AiExclusionIn, write: Writer) -> JSONResponse:
    """Keep an account out of every request to Claude for categories."""

    async def work(desk: Desk[SqlSearchStore]) -> AiExclusionOut:
        if not await desk.store.set_ai_excluded(account_id, excluded=body.excluded):
            raise NotFoundError("no such account")
        await log(
            desk,
            desk.ids.new(),
            "exclude_from_ai" if body.excluded else "include_in_ai",
            {"account_id": str(account_id)},
            target=("account", account_id),
        )
        await desk.reclassify()
        return AiExclusionOut(account_id=account_id, excluded=body.excluded)

    return await write.run(body, work, permission=Permission.ACCOUNTS_MANAGE)
