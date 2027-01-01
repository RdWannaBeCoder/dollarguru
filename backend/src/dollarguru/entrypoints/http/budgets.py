"""Budgets (docs/specs/M1.9.md §5).

Reads need `household.read`, writes `budgets.edit` (owners and adults). Every number is worked
out when asked, from the ledger as it is now. Money is a decimal string; money spent is positive
here, unlike a transaction's amount.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.identity.domain.roles import Permission
from dollarguru.contexts.ledger.application.edits import MAX_TAG
from dollarguru.contexts.ledger.infrastructure.search_store import SqlSearchStore
from dollarguru.contexts.planning.application import budgets
from dollarguru.db.web import Principal, household_principal, household_session
from dollarguru.engines import budgets as engine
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
from dollarguru.entrypoints.http.ledger import LedgerTxnOut
from dollarguru.entrypoints.planning import desk, reader

router = APIRouter(prefix="/v1", tags=["budgets"])

type Session = Annotated[AsyncSession, Depends(household_session)]
type Caller = Annotated[Principal, Depends(household_principal)]
type Ws = Annotated[SqlWorkspace, Depends(workspace)]
type PeriodKind = Literal["monthly", "quarterly", "annual", "biweekly", "semimonthly", "event"]
type RolloverKind = Literal["none", "unused", "overspent", "both"]
type Name = Annotated[str, StringConstraints(min_length=1, max_length=80)]
type Tag = Annotated[str, StringConstraints(min_length=1, max_length=MAX_TAG)]
type Key = Annotated[str, StringConstraints(min_length=1, max_length=200)]

PAGE_MAX = 200
LINE = r"^(rest|[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})$"


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ───────────── what comes back


class CarryOut(_Out):
    rollover: RolloverKind
    cap: MoneyOut | None

    @classmethod
    def of(cls, c: engine.Carry) -> CarryOut:
        return cls(rollover=c.rollover.value, cap=MoneyOut.maybe(c.cap))


class FiguresOut(_Out):
    planned: MoneyOut
    carried_in: MoneyOut = Field(description="From the period before; negative when overspent")
    available: MoneyOut = Field(description="Planned plus carried in")
    spent: MoneyOut
    pending: MoneyOut = Field(description="Not in `spent`, but in `projected`")
    remaining: MoneyOut
    used_percent: int | None = Field(description="null when nothing is available")
    projected: MoneyOut | None = Field(
        description="At the end of the period; null without history to go by"
    )
    status: Literal["on_track", "near", "heading_over", "over"]
    threshold: int | None = Field(description="The highest threshold reached, in percent")

    @classmethod
    def of(cls, f: engine.Figures) -> FiguresOut:
        return cls(
            planned=MoneyOut.of(f.planned),
            carried_in=MoneyOut.of(f.carried_in),
            available=MoneyOut.of(f.available),
            spent=MoneyOut.of(f.spent),
            pending=MoneyOut.of(f.pending),
            remaining=MoneyOut.of(f.remaining),
            used_percent=f.used_pct,
            projected=MoneyOut.maybe(f.projected),
            status=f.status.value,
            threshold=f.threshold,
        )


class BudgetLineOut(_Out):
    id: UUID
    name: str | None = Field(description="null: use the category's own name")
    category_ids: list[UUID]
    carry: CarryOut
    figures: FiguresOut


class BudgetFilterOut(_Out):
    account_ids: list[UUID]
    tags: list[str]
    merchant_keys: list[str]
    without_tags: list[str]
    business: bool
    by_hand: bool


class BudgetPeriodOut(_Out):
    start: date
    end: date
    days: int
    days_elapsed: int
    total: FiguresOut
    lines: list[BudgetLineOut]
    everything_else: FiguresOut
    everything_else_carry: CarryOut
    history_periods: int = Field(description="Earlier periods the projection is based on")
    early_estimate: bool = Field(description="Based on fewer than three")
    unsorted_count: int = Field(description="Transactions here without a category yet")
    unsorted: MoneyOut


class BudgetDetail(_Out):
    id: UUID
    name: str
    period_type: PeriodKind
    start_on: date
    end_on: date | None
    second_day: int | None
    on_home: bool
    archived: bool
    version: int = Field(description="Send as `expected_version` when changing the plan")
    thresholds: list[int]
    filter: BudgetFilterOut
    period: BudgetPeriodOut
    unconverted_count: int = Field(
        description="Transactions without an exchange rate, left out of every number"
    )
    engine_version: str
    inputs_hash: str

    @classmethod
    def of(cls, v: budgets.BudgetView) -> BudgetDetail:
        b, s, flt = v.budget, v.budget.schedule, v.view.plan.filter
        return cls(
            id=b.budget_id,
            name=b.name,
            period_type=s.type.value,
            start_on=s.start_on,
            end_on=s.end_on,
            second_day=s.second_day,
            on_home=b.on_home,
            archived=b.archived,
            version=b.version,
            thresholds=list(v.view.plan.thresholds),
            filter=BudgetFilterOut(
                account_ids=sorted(flt.account_ids),
                tags=sorted(flt.tags),
                merchant_keys=sorted(flt.merchant_keys),
                without_tags=sorted(flt.without_tags),
                business=flt.business,
                by_hand=flt.by_hand,
            ),
            period=_period(b, v.view),
            unconverted_count=v.unconverted,
            engine_version=v.result.engine_version,
            inputs_hash=v.result.inputs_hash,
        )


def _period(b: budgets.StoredBudget, v: engine.PeriodView) -> BudgetPeriodOut:
    figures, names = dict(v.lines), b.names_of(v.plan)
    return BudgetPeriodOut(
        start=v.period.start,
        end=v.period.end,
        days=v.period.days,
        days_elapsed=v.days_elapsed,
        total=FiguresOut.of(v.total),
        lines=[
            BudgetLineOut(
                id=x.line_id,
                name=names.get(x.line_id),
                category_ids=sorted(x.category_ids),
                carry=CarryOut.of(x.carry),
                figures=FiguresOut.of(figures[x.line_id]),
            )
            for x in v.plan.lines
        ],
        everything_else=FiguresOut.of(v.rest),
        everything_else_carry=CarryOut.of(v.plan.rest),
        history_periods=v.history_periods,
        early_estimate=v.early_estimate,
        unsorted_count=v.unsorted_count,
        unsorted=MoneyOut.of(v.unsorted),
    )


class BudgetList(_Out):
    budgets: list[BudgetDetail]


class BudgetHistory(_Out):
    periods: list[BudgetPeriodOut] = Field(description="Newest first, the current one included")
    engine_version: str
    inputs_hash: str


class BudgetTxnOut(_Out):
    transaction: LedgerTxnOut
    line_id: UUID | None = Field(description="null: Everything else")
    counted: MoneyOut = Field(description="What the budget counts; money spent is positive")
    by_hand: bool


class BudgetTxnPage(_Out):
    transactions: list[BudgetTxnOut]
    total: int
    next_offset: int | None


class CountsInOut(_Out):
    budget_id: UUID
    name: str
    counted: MoneyOut | None = Field(description="null: not in this budget")
    line_id: UUID | None
    period_start: date | None
    choice: Literal["added", "removed"] | None = Field(description="What someone chose by hand")
    count_on: date | None


class TxnBudgets(_Out):
    budgets: list[CountsInOut]


class SuggestedAmount(_Out):
    category_id: UUID
    amount: MoneyOut


class BudgetSuggestions(_Out):
    months: int = Field(description="Full months it is based on; 0: no history yet")
    total: MoneyOut
    categories: list[SuggestedAmount] = Field(description="The usual month, largest first")
    engine_version: str
    inputs_hash: str


class BudgetPickOut(_Out):
    budget_id: UUID
    transaction_id: UUID
    choice: Literal["added", "removed"] | None


# ───────────── what comes in


class CarryIn(_In):
    rollover: RolloverKind = "none"
    cap: MoneyIn | None = None

    def carry(self) -> engine.Carry:
        cap = self.cap.money() if self.cap is not None else None
        return engine.Carry(engine.Rollover(self.rollover), cap)


class BudgetLineIn(_In):
    id: UUID | None = Field(default=None, description="Of a line to keep; leave out for a new one")
    name: Name | None = None
    category_ids: list[UUID] = Field(min_length=1, max_length=50)
    planned: MoneyIn
    carry: CarryIn = CarryIn()


class BudgetFilterIn(_In):
    account_ids: list[UUID] = Field(default=[], max_length=50)
    tags: list[Tag] = Field(default=[], max_length=20)
    merchant_keys: list[Key] = Field(default=[], max_length=50)
    without_tags: list[Tag] = Field(default=[], max_length=20)
    business: bool = Field(default=False, description="Count business and rental rows too")
    by_hand: bool = Field(default=False, description="Count only what someone adds")


class PlanIn(_In):
    total: MoneyIn
    lines: list[BudgetLineIn] = Field(default=[], max_length=budgets.MAX_LINES)
    filter: BudgetFilterIn = BudgetFilterIn()
    thresholds: list[int] = Field(default=[80, 100], max_length=budgets.MAX_THRESHOLDS)
    everything_else_carry: CarryIn = CarryIn()

    def draft(self) -> budgets.PlanDraft:
        flt = self.filter
        return budgets.PlanDraft(
            total=self.total.money(),
            lines=tuple(
                budgets.LineDraft(
                    tuple(x.category_ids), x.planned.money(), x.id, x.name, x.carry.carry()
                )
                for x in self.lines
            ),
            filter=engine.Filter(
                account_ids=frozenset(flt.account_ids),
                tags=frozenset(flt.tags),
                merchant_keys=frozenset(flt.merchant_keys),
                without_tags=frozenset(flt.without_tags),
                business=flt.business,
                by_hand=flt.by_hand,
            ),
            thresholds=tuple(self.thresholds),
            rest=self.everything_else_carry.carry(),
        )


class BudgetIn(_In):
    name: Name
    period_type: PeriodKind
    start_on: date = Field(description="The first day of the first period")
    end_on: date | None = None
    second_day: int | None = Field(
        default=None, ge=1, le=31, description="semimonthly: the other day of the month"
    )
    on_home: bool = False
    plan: PlanIn


class BudgetPatch(_In):
    name: Name | None = None
    on_home: bool | None = None
    archived: bool | None = None


class PlanChangeIn(_In):
    expected_version: int = Field(ge=1)
    applies: budgets.Applies
    plan: PlanIn


class PickIn(_In):
    included: bool
    count_on: date | None = Field(
        default=None, description="Count it in the period that has this day"
    )


# ───────────── plumbing


def problem(exc: budgets.PlanningError) -> HTTPException:
    return HTTPException(exc.status, {"code": exc.code, "message": str(exc)})


async def _try[T](work: Awaitable[T]) -> T:
    try:
        return await work
    except budgets.PlanningError as exc:
        raise problem(exc) from None


def schedule_of(
    kind: str, start_on: date, end_on: date | None, second_day: int | None
) -> engine.Schedule:
    try:
        return engine.Schedule(engine.PeriodType(kind), start_on, end_on, second_day)
    except ValueError as exc:
        raise budgets.InvalidBudgetError(str(exc)) from None


def _reader(principal: Caller, session: Session, ws: Ws) -> budgets.Reader:
    _require(principal, Permission.HOUSEHOLD_READ)
    return reader(session, ws.clock.now())


type Reader = Annotated[budgets.Reader, Depends(_reader)]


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
        work: Callable[[budgets.Desk], Awaitable[BaseModel]],
        *,
        status_code: int = status.HTTP_200_OK,
    ) -> JSONResponse:
        _require(self.principal, Permission.BUDGETS_EDIT)
        made = desk(self.session, actor=_actor(self.principal), now=self.now)
        return await respond_once(
            self.session, self.request, self.principal, self.key, body, status_code,
            lambda: _try(work(made)), self.now,
        )  # fmt: skip


type Writer = Annotated[_Writer, Depends(_Writer)]


async def _shown(made: budgets.Desk, budget_id: UUID) -> BudgetDetail:
    return BudgetDetail.of(await budgets.view(made.read, budget_id))


# ───────────── routes


@router.get("/budgets", operation_id="listBudgets", responses=ERRORS)
async def list_budgets(
    read: Reader, archived: Annotated[bool, Query(description="Archived ones too")] = False
) -> BudgetList:
    """Every budget with its current period, or the nearest one when it isn't running."""
    found = await budgets.overview(read, archived=archived)
    return BudgetList(budgets=[BudgetDetail.of(v) for v in found])


@router.post(
    "/budgets",
    operation_id="createBudget",
    response_model=BudgetDetail,
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
)
async def create_budget(body: BudgetIn, write: Writer) -> JSONResponse:
    async def work(made: budgets.Desk) -> BudgetDetail:
        schedule = schedule_of(body.period_type, body.start_on, body.end_on, body.second_day)
        new_id = await budgets.create(
            made, body.name, schedule, body.plan.draft(), on_home=body.on_home
        )
        return await _shown(made, new_id)

    return await write.run(body, work, status_code=status.HTTP_201_CREATED)


@router.get("/budget-suggestions", operation_id="getBudgetSuggestions", responses=ERRORS)
async def get_suggestions(read: Reader) -> BudgetSuggestions:
    """The median of up to six full months per category, to start from. Nothing is saved."""
    found = await budgets.suggestions(read)
    return BudgetSuggestions(
        months=found.value.months,
        total=MoneyOut.of(found.value.total),
        categories=[
            SuggestedAmount(category_id=c, amount=MoneyOut.of(m)) for c, m in found.value.categories
        ],
        engine_version=found.engine_version,
        inputs_hash=found.inputs_hash,
    )


@router.get("/budgets/{budget_id}", operation_id="getBudget", responses=ERRORS)
async def get_budget(
    budget_id: UUID,
    read: Reader,
    on: Annotated[date | None, Query(description="A day of the period; default today")] = None,
) -> BudgetDetail:
    return BudgetDetail.of(await _try(budgets.view(read, budget_id, on=on)))


@router.patch(
    "/budgets/{budget_id}",
    operation_id="updateBudget",
    response_model=BudgetDetail,
    responses=ERRORS,
)
async def update_budget(budget_id: UUID, body: BudgetPatch, write: Writer) -> JSONResponse:
    """Rename, show on Home (one at a time), archive or bring back."""

    async def work(made: budgets.Desk) -> BudgetDetail:
        await budgets.update(
            made, budget_id, name=body.name, on_home=body.on_home, archived=body.archived
        )
        return await _shown(made, budget_id)

    return await write.run(body, work)


@router.post(
    "/budgets/{budget_id}/versions",
    operation_id="changeBudgetPlan",
    response_model=BudgetDetail,
    responses=ERRORS,
)
async def change_plan(budget_id: UUID, body: PlanChangeIn, write: Writer) -> JSONResponse:
    """A new plan from a period on. Periods before it keep the plan they had."""

    async def work(made: budgets.Desk) -> BudgetDetail:
        await budgets.change_plan(
            made,
            budget_id,
            body.plan.draft(),
            applies=body.applies,
            expected_version=body.expected_version,
        )
        return await _shown(made, budget_id)

    return await write.run(body, work)


@router.get("/budgets/{budget_id}/periods", operation_id="listBudgetPeriods", responses=ERRORS)
async def list_periods(budget_id: UUID, read: Reader) -> BudgetHistory:
    """Planned against actual for the current period and up to 23 before it (FR-051)."""
    found = await _try(budgets.history(read, budget_id))
    return BudgetHistory(
        periods=[_period(found.budget, v) for v in found.result.value],
        engine_version=found.result.engine_version,
        inputs_hash=found.result.inputs_hash,
    )


@router.get(
    "/budgets/{budget_id}/transactions",
    operation_id="listBudgetTransactions",
    responses=ERRORS,
)
async def list_transactions(
    *,
    budget_id: UUID,
    read: Reader,
    session: Session,
    on: Annotated[date | None, Query(description="A day of the period; default today")] = None,
    # One string, not a union: the iOS client generator drops a parameter with several types.
    line: Annotated[
        str | None, Query(pattern=LINE, description='A line\'s id, or "rest" for Everything else')
    ] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=PAGE_MAX)] = 50,
) -> BudgetTxnPage:
    """What is behind the numbers, newest first."""
    part = line if line in {None, budgets.EVERYTHING_ELSE} else UUID(line)
    found = await _try(budgets.transactions(read, budget_id, on=on, line=part))
    page = found[offset : offset + limit]
    rows = {t.txn_id: t for t in await SqlSearchStore(session).found([c.txn_id for c in page])}
    after = offset + limit
    return BudgetTxnPage(
        transactions=[
            BudgetTxnOut(
                transaction=LedgerTxnOut.of(rows[c.txn_id]),
                line_id=c.line_id,
                counted=MoneyOut.of(c.spent),
                by_hand=c.by_hand,
            )
            for c in page
        ],
        total=len(found),
        next_offset=after if after < len(found) else None,
    )


@router.put(
    "/budgets/{budget_id}/picks/{transaction_id}",
    operation_id="pickBudgetTransaction",
    response_model=BudgetPickOut,
    responses=ERRORS,
)
async def put_pick(
    budget_id: UUID, transaction_id: UUID, body: PickIn, write: Writer
) -> JSONResponse:
    """Add a transaction to this budget, take it out, or count it in another period."""

    async def work(made: budgets.Desk) -> BudgetPickOut:
        await budgets.pick(
            made, budget_id, transaction_id, engine.Pick(body.included, body.count_on)
        )
        return BudgetPickOut(
            budget_id=budget_id,
            transaction_id=transaction_id,
            choice="added" if body.included else "removed",
        )

    return await write.run(body, work)


@router.delete(
    "/budgets/{budget_id}/picks/{transaction_id}",
    operation_id="resetBudgetTransaction",
    response_model=BudgetPickOut,
    responses=ERRORS,
)
async def delete_pick(budget_id: UUID, transaction_id: UUID, write: Writer) -> JSONResponse:
    """Forget the choice: the plan decides again."""

    async def work(made: budgets.Desk) -> BudgetPickOut:
        await budgets.unpick(made, budget_id, transaction_id)
        return BudgetPickOut(budget_id=budget_id, transaction_id=transaction_id, choice=None)

    return await write.run(None, work)


@router.get(
    "/transactions/{transaction_id}/budgets",
    operation_id="listTransactionBudgets",
    responses=ERRORS,
)
async def transaction_budgets(transaction_id: UUID, read: Reader) -> TxnBudgets:
    """Every budget that isn't archived, and whether this transaction counts in it (FR-044)."""
    return TxnBudgets(
        budgets=[
            CountsInOut(
                budget_id=c.budget.budget_id,
                name=c.budget.name,
                counted=MoneyOut.of(c.counted.spent) if c.counted else None,
                line_id=c.counted.line_id if c.counted else None,
                period_start=c.period.start if c.period else None,
                choice=None if c.pick is None else "added" if c.pick.included else "removed",
                count_on=c.pick.count_on if c.pick else None,
            )
            for c in await _try(budgets.counting(read, transaction_id))
        ]
    )
