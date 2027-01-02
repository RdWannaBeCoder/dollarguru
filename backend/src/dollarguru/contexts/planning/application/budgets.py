"""Budgets a person makes and reads (FR-040 to FR-051; docs/specs/M1.9.md §3).

A budget is a plan plus the transactions someone added or took out by hand. What was spent is
never stored: each read takes the household's spending rows from the ledger's spending service
and lets `engines/budgets.py` work out the rest. Writes are audited; a plan change is a new
version and answers `409` when it was based on an older one.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Literal, Protocol
from uuid import UUID

from dollarguru.contexts.ledger.application import spending
from dollarguru.contexts.ledger.application.classification import CategoryRow
from dollarguru.contexts.platform.application.audit import AuditEntry, AuditStore, record
from dollarguru.contexts.platform.application.fx import FxReadStore
from dollarguru.core.engine import EngineResult
from dollarguru.core.money import Money
from dollarguru.engines import budgets as engine
from dollarguru.engines.categorize import UNCATEGORIZED

MAX_LINES = 50
MAX_BUDGETS = 100
MAX_THRESHOLDS = 5
MAX_PERCENT = 500
PAST_PERIODS = 24  # shown at once in a budget's history
NEVER = frozenset({"income", "transfer"})  # groups no budget can cover
NO_CARRY = engine.Carry()
NO_FILTER = engine.Filter()

type Applies = Literal["this_period_only", "from_this_period", "from_next_period"]


class PlanningError(Exception):
    code = "planning_error"
    status = 400


class NotFoundError(PlanningError):
    code = "not_found"
    status = 404


class InvalidBudgetError(PlanningError):
    code = "invalid_input"
    status = 422


class ConflictError(PlanningError):
    code = "conflict"
    status = 409


@dataclass(frozen=True, slots=True)
class StoredVersion:
    """One plan, with the names the engine has no use for."""

    plan: engine.PlanVersion
    names: Mapping[UUID, str | None]  # of its lines; None: the category's own name
    author: str
    at: datetime


@dataclass(frozen=True, slots=True)
class StoredBudget:
    budget_id: UUID
    name: str
    schedule: engine.Schedule
    on_home: bool
    archived: bool
    versions: tuple[StoredVersion, ...]  # oldest first
    picks: Mapping[UUID, engine.Pick] = field(default_factory=dict[UUID, engine.Pick])

    @property
    def version(self) -> int:
        return self.versions[-1].plan.version

    def names_of(self, plan: engine.Plan) -> Mapping[UUID, str | None]:
        return next(v.names for v in reversed(self.versions) if v.plan.plan == plan)


class BudgetStore(Protocol):
    async def budgets(self, *, archived: bool) -> list[StoredBudget]:
        """The household's budgets, oldest first, without archived ones unless asked."""
        ...

    async def budget(self, budget_id: UUID, *, lock: bool = False) -> StoredBudget | None: ...
    async def add(self, budget: StoredBudget, actor: str, at: datetime) -> None: ...
    async def add_version(self, budget_id: UUID, version: StoredVersion) -> None: ...
    async def clear_home(self) -> None: ...
    async def update(
        self, budget_id: UUID, *, name: str, on_home: bool, archived_at: datetime | None
    ) -> None: ...
    async def set_pick(
        self, budget_id: UUID, txn_id: UUID, pick: engine.Pick, actor: str, at: datetime
    ) -> None: ...
    async def drop_picks(self, budget_id: UUID, txn_ids: Sequence[UUID]) -> None: ...


@dataclass(slots=True)
class Reader:
    """Everything a read needs, in one household transaction."""

    store: BudgetStore
    ledger: spending.SpendingStore
    fx: FxReadStore
    today: date


class Ids(Protocol):
    def new(self) -> UUID: ...


@dataclass(slots=True)
class Desk:
    read: Reader
    audit: AuditStore
    ids: Ids
    actor: str  # user:<id>
    now: datetime

    async def log(self, action: str, budget_id: UUID, **meta: str) -> None:
        entry = AuditEntry(self.actor, f"budget.{action}", "budget", str(budget_id), meta=meta)
        await record(self.audit, entry)


# ───────────── reading


@dataclass(frozen=True, slots=True)
class BudgetView:
    budget: StoredBudget
    result: EngineResult[tuple[engine.PeriodView, ...]]
    unconverted: int  # transactions without an exchange rate, in no number here
    visible: frozenset[UUID]  # the accounts this person sees

    @property
    def view(self) -> engine.PeriodView:
        return self.result.value[0]

    @property
    def account_ids(self) -> list[UUID]:
        """The accounts the plan is limited to, as far as this person may know of them."""
        return sorted(self.view.plan.filter.account_ids & self.visible)


@dataclass(frozen=True, slots=True)
class _Rows:
    items: tuple[engine.Item, ...]
    parents: Mapping[UUID, UUID | None]
    spending: spending.Spending
    accounts: frozenset[UUID]


def _item(r: spending.SpendingRow) -> engine.Item:
    return engine.Item(
        txn_id=r.txn_id,
        line_no=r.line_no,
        day=r.day,
        amount=r.amount,
        category_id=r.category_id,
        group=r.group,
        unsorted=r.category_key == UNCATEGORIZED,
        pending=r.pending,
        business=r.business,
        account_id=r.account_id,
        merchant_key=r.merchant_key,
        tags=r.tags,
    )


def _engine(b: StoredBudget) -> engine.Budget:
    return engine.Budget(b.schedule, tuple(v.plan for v in b.versions), b.picks)


def _tags(b: StoredBudget) -> frozenset[str]:
    """An event takes its tagged rows whatever their date."""
    if b.schedule.type is not engine.PeriodType.EVENT:
        return frozenset()
    return frozenset(t for v in b.versions for t in v.plan.plan.filter.tags)


def _wanted(wants: Iterable[tuple[StoredBudget, date]]) -> spending.Wanted:
    found = list(wants)
    return spending.Wanted(
        first_day=min((day for _, day in found), default=None),
        tags=frozenset(t for b, _ in found for t in _tags(b)),
        txn_ids=frozenset(t for b, _ in found for t in b.picks),
    )


async def _follow(read: Reader, budgets: list[StoredBudget]) -> list[StoredBudget]:
    """Picks on a pending row that has posted since are about the posted one."""
    now = await read.ledger.current_ids(sorted({t for b in budgets for t in b.picks}))
    return [
        replace(
            b,
            # A choice made on the row itself wins over one carried from what it replaced.
            picks={now.get(t, t): p for t, p in b.picks.items() if now.get(t, t) != t}
            | {t: p for t, p in b.picks.items() if now.get(t, t) == t},
        )
        for b in budgets
    ]


async def _rows(read: Reader, wanted: spending.Wanted) -> _Rows:
    found = await spending.load(read.ledger, read.fx, wanted)
    parents = {c.category_id: c.parent_id for c in await read.ledger.categories()}
    accounts = frozenset(await read.ledger.account_names())
    return _Rows(tuple(_item(r) for r in found.rows), parents, found, accounts)


def _evaluate(
    b: StoredBudget, rows: _Rows, needed: date, today: date, periods: Sequence[int]
) -> BudgetView:
    tags = _tags(b)
    # Only this budget's rows, so its inputs hash doesn't depend on which others were read.
    items = [i for i in rows.items if i.day >= needed or i.txn_id in b.picks or tags & i.tags]
    result = engine.evaluate(
        _engine(b),
        items,
        rows.parents,
        as_of=today,
        history_from=rows.spending.history_from,
        periods=periods,
    )
    return BudgetView(b, result, len(rows.spending.unconverted), rows.accounts)


async def overview(read: Reader, *, archived: bool = False) -> list[BudgetView]:
    """Every budget with its current period, or its nearest one when it isn't running."""
    budgets = await _follow(read, await read.store.budgets(archived=archived))
    if not budgets:
        return []
    at = {b.budget_id: b.schedule.nearest(read.today) for b in budgets}
    needed = {b.budget_id: engine.first_day_needed(_engine(b), at[b.budget_id]) for b in budgets}
    rows = await _rows(read, _wanted((b, needed[b.budget_id]) for b in budgets))
    return [_evaluate(b, rows, needed[b.budget_id], read.today, [at[b.budget_id]]) for b in budgets]


async def _one(read: Reader, budget_id: UUID) -> StoredBudget:
    found = await read.store.budget(budget_id)
    if found is None:
        raise NotFoundError("no such budget")
    [followed] = await _follow(read, [found])
    return followed


def _index(b: StoredBudget, on: date | None, today: date) -> int:
    if on is None:
        return b.schedule.nearest(today)
    n = b.schedule.index(on)
    if n is None:
        raise NotFoundError("the budget has no period on that day")
    return n


async def view(read: Reader, budget_id: UUID, *, on: date | None = None) -> BudgetView:
    b = await _one(read, budget_id)
    n = _index(b, on, read.today)
    needed = engine.first_day_needed(_engine(b), n)
    return _evaluate(b, await _rows(read, _wanted([(b, needed)])), needed, read.today, [n])


async def history(read: Reader, budget_id: UUID) -> BudgetView:
    """Planned against actual, newest first: the current period and up to 23 before it."""
    b = await _one(read, budget_id)
    last = b.schedule.nearest(read.today)
    periods = list(range(last, max(-1, last - PAST_PERIODS), -1))
    needed = min(
        b.schedule.period(periods[-1]).start,
        engine.first_day_needed(_engine(b), last),
    )
    rows = await _rows(read, _wanted([(b, needed)]))
    return _evaluate(b, rows, needed, read.today, periods)


@dataclass(frozen=True, slots=True)
class Counted:
    txn_id: UUID
    day: date
    line_id: UUID | None  # of its largest part; None: Everything else
    spent: Money  # what the budget counts of it, in the budget's currency
    by_hand: bool


def _by_txn(b: StoredBudget, placed: Iterable[engine.Placed]) -> list[Counted]:
    """One entry per transaction and period, newest first."""
    parts: dict[UUID, list[engine.Placed]] = {}
    for p in placed:
        parts.setdefault(p.item.txn_id, []).append(p)
    out: list[Counted] = []
    for txn_id, found in parts.items():
        top = max(found, key=lambda p: (abs(p.item.amount.amount_minor), -p.item.line_no))
        spent = Money.zero(top.item.amount.currency)
        for p in found:
            spent += p.item.spent
        out.append(Counted(txn_id, top.item.day, top.line_id, spent, txn_id in b.picks))
    return sorted(out, key=lambda c: (c.day, c.txn_id), reverse=True)


EVERYTHING_ELSE = "rest"


async def transactions(
    read: Reader, budget_id: UUID, *, on: date | None, line: UUID | str | None
) -> list[Counted]:
    """What is behind a period's numbers; `line` narrows it to a line or Everything else."""
    b = await _one(read, budget_id)
    n = _index(b, on, read.today)
    rows = await _rows(read, _wanted([(b, b.schedule.period(n).start)]))
    wanted = None if line == EVERYTHING_ELSE else line
    return _by_txn(
        b,
        (
            p
            for p in engine.place(_engine(b), rows.items, rows.parents)
            if p.period == n and (line is None or p.line_id == wanted)
        ),
    )


@dataclass(frozen=True, slots=True)
class CountsIn:
    budget: StoredBudget
    counted: Counted | None  # None: the transaction is not in this budget
    period: engine.Period | None
    pick: engine.Pick | None


async def counting(read: Reader, txn_id: UUID) -> list[CountsIn]:
    """Each running or past budget, and whether the transaction counts in it (FR-044)."""
    if (await read.ledger.current_ids([txn_id])).get(txn_id) != txn_id:
        raise NotFoundError("no such transaction, or it was replaced")
    budgets = await _follow(read, await read.store.budgets(archived=False))
    rows = await _rows(read, spending.Wanted(txn_ids=frozenset({txn_id})))
    items = [i for i in rows.items if i.txn_id == txn_id]
    out: list[CountsIn] = []
    for b in budgets:
        placed = engine.place(_engine(b), items, rows.parents)
        found = _by_txn(b, placed)
        period = b.schedule.period(placed[0].period) if placed else None
        out.append(CountsIn(b, found[0] if found else None, period, b.picks.get(txn_id)))
    return out


async def suggestions(read: Reader) -> EngineResult[engine.Suggestion]:
    """Usual months, to start a first budget from; nothing is saved."""
    oldest = engine.Schedule(engine.PeriodType.MONTHLY, read.today.replace(day=1)).period(
        -engine.HISTORY
    )
    rows = await _rows(read, spending.Wanted(first_day=oldest.start))
    return engine.suggest(
        rows.items,
        rows.spending.currency,
        as_of=read.today,
        history_from=rows.spending.history_from,
    )


# ───────────── writing


@dataclass(frozen=True, slots=True)
class LineDraft:
    category_ids: tuple[UUID, ...]
    planned: Money
    line_id: UUID | None = None  # None: a new line
    name: str | None = None
    carry: engine.Carry = NO_CARRY


@dataclass(frozen=True, slots=True)
class PlanDraft:
    total: Money
    lines: tuple[LineDraft, ...] = ()
    filter: engine.Filter = NO_FILTER
    thresholds: tuple[int, ...] = (80, 100)
    rest: engine.Carry = NO_CARRY


def _check_name(name: str) -> str:
    name = name.strip()
    if not 1 <= len(name) <= 80:  # noqa: PLR2004 - the column's limit
        raise InvalidBudgetError("a name has 1 to 80 characters")
    return name


def _check_category(found: CategoryRow | None, flt: engine.Filter, before: frozenset[UUID]) -> None:
    if found is None:
        raise InvalidBudgetError("no such category")
    if found.archived and found.category_id not in before:
        raise InvalidBudgetError(f"{found.name} is hidden; show it again to use it")
    if found.group in NEVER:
        raise InvalidBudgetError(f"{found.name} is not spending, so a budget can't cover it")
    if found.group == "business" and not flt.business:
        raise InvalidBudgetError(f"{found.name} needs business rows to count in this budget")


async def _accounts(
    read: Reader, flt: engine.Filter, before: Sequence[StoredVersion]
) -> engine.Filter:
    """A household budget can only be limited to accounts everyone sees. One that was closed
    since stays in the plan: dropping it could widen the budget to every account."""
    visible = (await read.ledger.account_names()).keys()
    had = before[-1].plan.plan.filter.account_ids if before else frozenset[UUID]()
    if not flt.account_ids <= visible:
        raise InvalidBudgetError("no such account")
    if flt.account_ids - had - await read.ledger.shared_accounts():
        raise InvalidBudgetError("this account is not shared, so a household budget can't use it")
    return replace(flt, account_ids=flt.account_ids | (had - visible))


async def _plan(
    desk: Desk, draft: PlanDraft, before: Sequence[StoredVersion]
) -> tuple[engine.Plan, dict[UUID, str | None]]:
    """The draft checked against the household's own accounts, categories and currency."""
    base = await desk.read.ledger.base_currency()
    amounts = [draft.total, *(x.planned for x in draft.lines)]
    caps = [c.cap for c in (draft.rest, *(x.carry for x in draft.lines)) if c.cap is not None]
    if any(m.currency != base for m in (*amounts, *caps)):
        raise InvalidBudgetError(f"a budget is in the household's currency, {base.code}")
    if any(m.is_negative() for m in (*amounts, *caps)):
        raise InvalidBudgetError("amounts can't be negative")
    if len(draft.lines) > MAX_LINES:
        raise InvalidBudgetError(f"a budget has at most {MAX_LINES} lines")
    marks = draft.thresholds
    if len(marks) > MAX_THRESHOLDS or any(not 1 <= t <= MAX_PERCENT for t in marks):
        raise InvalidBudgetError("thresholds are up to five percentages from 1 to 500")
    flt = await _accounts(desk.read, draft.filter, before)
    categories = {c.category_id: c for c in await desk.read.ledger.categories()}
    # Lines of any version, as a one-period plan may have left some out.
    old = [x for v in before for x in v.plan.plan.lines]
    had = frozenset(c for x in old for c in x.category_ids)
    known, names = {x.line_id for x in old}, dict[UUID, str | None]()
    lines: list[engine.Line] = []
    for x in draft.lines:
        if not x.category_ids:
            raise InvalidBudgetError("every line needs a category")
        if len(x.category_ids) > 1 and not (x.name or "").strip():
            raise InvalidBudgetError("a line with several categories needs a name")
        for c in x.category_ids:
            _check_category(categories.get(c), draft.filter, had)
        if x.line_id is not None and (x.line_id not in known or x.line_id in names):
            raise InvalidBudgetError("no such line; reload the budget")
        line_id = x.line_id or desk.ids.new()
        names[line_id] = _check_name(x.name) if (x.name or "").strip() and x.name else None
        lines.append(engine.Line(line_id, frozenset(x.category_ids), x.planned, x.carry))
    try:
        plan = engine.Plan(draft.total, tuple(lines), flt, tuple(sorted(set(marks))), draft.rest)
    except ValueError as exc:
        raise InvalidBudgetError(str(exc)) from None
    return plan, names


async def create(
    desk: Desk, name: str, schedule: engine.Schedule, draft: PlanDraft, *, on_home: bool = False
) -> UUID:
    name = _check_name(name)
    if len(await desk.read.store.budgets(archived=True)) >= MAX_BUDGETS:
        raise InvalidBudgetError(f"a household has at most {MAX_BUDGETS} budgets")
    plan, names = await _plan(desk, draft, ())
    first = engine.PlanVersion(1, schedule.start_on, False, plan)
    made = StoredBudget(
        desk.ids.new(), name, schedule, on_home, False,
        (StoredVersion(first, names, desk.actor, desk.now),),
    )  # fmt: skip
    if on_home:
        await desk.read.store.clear_home()
    await desk.read.store.add(made, desk.actor, desk.now)
    await desk.log("created", made.budget_id, period=schedule.type.value)
    return made.budget_id


async def _locked(desk: Desk, budget_id: UUID) -> StoredBudget:
    found = await desk.read.store.budget(budget_id, lock=True)
    if found is None:
        raise NotFoundError("no such budget")
    return found


async def change_plan(
    desk: Desk, budget_id: UUID, draft: PlanDraft, *, applies: Applies, expected_version: int
) -> None:
    """A new version from a period's first day. Periods before it keep the plan they had."""
    b = await _locked(desk, budget_id)
    if b.archived:
        raise InvalidBudgetError("this budget is archived; bring it back to change it")
    if b.version != expected_version:
        raise ConflictError("the budget changed since you opened it; reload it")
    n = b.schedule.nearest(desk.read.today)
    if applies == "from_next_period":
        n += 1
    start = b.schedule.period(n).start
    if b.schedule.index(start) != n:
        raise InvalidBudgetError("the budget has no next period")
    only = applies == "this_period_only"
    plan, names = await _plan(desk, draft, b.versions)
    version = engine.PlanVersion(b.version + 1, start, only, plan)
    await desk.read.store.add_version(
        budget_id, StoredVersion(version, names, desk.actor, desk.now)
    )
    await desk.log("plan_changed", budget_id, version=str(version.version), applies=applies)


async def update(
    desk: Desk,
    budget_id: UUID,
    *,
    name: str | None = None,
    on_home: bool | None = None,
    archived: bool | None = None,
) -> None:
    """Rename, show on Home (one budget at a time), archive or bring back."""
    b = await _locked(desk, budget_id)
    gone = b.archived if archived is None else archived
    home = (b.on_home if on_home is None else on_home) and not gone
    if on_home and gone:
        raise InvalidBudgetError("an archived budget can't be on Home")
    if home and not b.on_home:
        await desk.read.store.clear_home()
    await desk.read.store.update(
        budget_id,
        name=b.name if name is None else _check_name(name),
        on_home=home,
        archived_at=desk.now if gone else None,
    )
    await desk.log("updated", budget_id, archived=str(gone).lower(), on_home=str(home).lower())


async def pick(desk: Desk, budget_id: UUID, txn_id: UUID, choice: engine.Pick) -> None:
    """Add a transaction to a budget, take it out, or count it in another period."""
    b = await _locked(desk, budget_id)
    if (await desk.read.ledger.current_ids([txn_id])).get(txn_id) != txn_id:
        raise NotFoundError("no such transaction, or it was replaced; reload it")
    if not await desk.read.ledger.is_shared(txn_id):
        raise InvalidBudgetError("its account is not shared, so a household budget can't count it")
    if choice.count_on is not None and b.schedule.index(choice.count_on) is None:
        raise InvalidBudgetError("the budget has no period on that day")
    await _forget(desk, b, txn_id)
    await desk.read.store.set_pick(budget_id, txn_id, choice, desk.actor, desk.now)
    action = "transaction_added" if choice.included else "transaction_removed"
    await desk.log(action, budget_id, txn_id=str(txn_id))


async def unpick(desk: Desk, budget_id: UUID, txn_id: UUID) -> None:
    """Back to what the plan says about it."""
    b = await _locked(desk, budget_id)
    if txn_id not in await desk.read.ledger.current_ids([txn_id]):
        raise NotFoundError("no such transaction")
    await _forget(desk, b, txn_id)
    await desk.log("transaction_reset", budget_id, txn_id=str(txn_id))


async def _forget(desk: Desk, b: StoredBudget, txn_id: UUID) -> None:
    """Choices on the row and on the pending rows it replaced."""
    now = await desk.read.ledger.current_ids(sorted(b.picks))
    old = [t for t in b.picks if now.get(t, t) == txn_id]
    await desk.read.store.drop_picks(b.budget_id, old)
