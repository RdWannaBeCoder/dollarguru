"""Budgets: what counts, how much is left, and where the period is heading
(FR-040 to FR-051, INV-09; docs/specs/M1.9.md §3).

Pure, in one currency. A budget is a view: it reads spending rows and never changes them, so one
row can count in many budgets. Every result is worked out from the plan and the rows each time,
which is why a late row or a changed category is right at once, also in what rolled over.

What counts in a budget:

- the `essential` and `discretionary` groups, split by split; money back lowers spending
- not money in that nobody has sorted yet: `uncategorized` sits in `discretionary`, so adding it
  up would hide spending
- `savings` and `debt` only when a line names the category, `business` only when the plan says so
- never `income` or `transfer`

Periods are numbered from the budget's first (0). Negative numbers are earlier stretches of the
same shape; only the projection looks at those.
"""

from __future__ import annotations

from calendar import monthrange
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from functools import cached_property
from uuid import UUID

from dollarguru.core.currency import Currency
from dollarguru.core.decimals import Rounding
from dollarguru.core.engine import EngineResult
from dollarguru.core.errors import CurrencyMismatchError
from dollarguru.core.money import Money, sum_money

ENGINE_VERSION = "budgets/1"
SPENDING = frozenset({"essential", "discretionary"})
BY_LINE = frozenset({"savings", "debt"})
HISTORY = 6  # earlier periods a projection looks at
FULL_HISTORY = 3  # fewer than this: an average, and an early estimate
# A period is history only with at least this share of the busiest one's rows. Months before an
# account was connected would otherwise pull "usual" spending down to nothing.
COVERAGE = 4
MAX_CLAMPED_DAY = 27  # the earlier of two days a month has to exist in every month


class PeriodType(StrEnum):
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"
    ANNUAL = "annual"
    BIWEEKLY = "biweekly"
    SEMIMONTHLY = "semimonthly"
    EVENT = "event"


_MONTHS = {PeriodType.MONTHLY: 1, PeriodType.QUARTERLY: 3, PeriodType.ANNUAL: 12}
_TWO_WEEKS = 14


@dataclass(frozen=True, slots=True)
class Period:
    start: date
    end: date  # its last day

    def has(self, day: date) -> bool:
        return self.start <= day <= self.end

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1


def _in_month(year: int, month0: int, day: int) -> date:
    """`day` of a month counted from zero, or the month's last day when it is shorter."""
    year, month = year + month0 // 12, month0 % 12 + 1
    return date(year, month, min(day, monthrange(year, month)[1]))


@dataclass(frozen=True, slots=True)
class Schedule:
    type: PeriodType
    start_on: date
    end_on: date | None = None
    second_day: int | None = None  # semimonthly: the other day of the month

    def __post_init__(self) -> None:
        if self.end_on is not None and self.end_on < self.start_on:
            raise ValueError("the end is before the start")
        if self.type is PeriodType.EVENT and self.end_on is None:
            raise ValueError("an event needs an end date")
        if (self.type is PeriodType.SEMIMONTHLY) != (self.second_day is not None):
            raise ValueError("twice a month needs a second day, and nothing else does")
        if self.second_day is not None and (
            not 1 <= self.second_day <= 31  # noqa: PLR2004 - days of a month
            or self.second_day == self.start_on.day
            or min(self.second_day, self.start_on.day) > MAX_CLAMPED_DAY
        ):
            raise ValueError("choose two different days, one of them no later than the 27th")

    def _start(self, n: int) -> date:
        first = self.start_on
        month0 = first.month - 1
        if self.type is PeriodType.BIWEEKLY:
            return first + timedelta(days=_TWO_WEEKS * n)
        if self.second_day is not None:
            low, high = sorted((first.day, self.second_day))
            k = n + (1 if first.day == high else 0)
            return _in_month(first.year, month0 + k // 2, high if k % 2 else low)
        return _in_month(first.year, month0 + n * _MONTHS[self.type], first.day)

    def period(self, n: int) -> Period:
        """The period's full shape; `end_on` cuts the last one short."""
        if self.type is PeriodType.EVENT and self.end_on is not None:
            return Period(self.start_on, self.end_on)
        end = self._start(n + 1) - timedelta(days=1)
        if self.end_on is not None and self._start(n) <= self.end_on < end:
            end = self.end_on
        return Period(self._start(n), end)

    def index(self, day: date) -> int | None:
        """The budget's period that has the day; None before it starts and after it ends."""
        if day < self.start_on or (self.end_on is not None and day > self.end_on):
            return None
        if self.type is PeriodType.EVENT:
            return 0
        months = (day.year - self.start_on.year) * 12 + day.month - self.start_on.month
        if self.type is PeriodType.BIWEEKLY:
            return (day - self.start_on).days // _TWO_WEEKS
        n = months * 2 + 1 if self.second_day is not None else months // _MONTHS[self.type]
        while self._start(n) > day:
            n -= 1
        return n

    def nearest(self, day: date) -> int:
        """The period that has the day, or the first or last one when the budget isn't running."""
        last = self.end_on if self.end_on is not None and day > self.end_on else None
        return self.index(last or max(day, self.start_on)) or 0

    def earlier(self, n: int) -> list[int]:
        """Stretches like period `n` before it, newest first. Twice a month compares first halves
        with first halves, as rent and pay differ between them. An event has none."""
        if self.type is PeriodType.EVENT:
            return []
        if self.type is PeriodType.ANNUAL:
            return [n - 1]
        step = 2 if self.type is PeriodType.SEMIMONTHLY else 1
        return [n - step * k for k in range(1, HISTORY + 1)]


class Rollover(StrEnum):
    NONE = "none"
    UNUSED = "unused"
    OVERSPENT = "overspent"
    BOTH = "both"


@dataclass(frozen=True, slots=True)
class Carry:
    """What moves to the next period, at most `cap` either way."""

    rollover: Rollover = Rollover.NONE
    cap: Money | None = None

    def of(self, left: Money) -> Money:
        zero = Money.zero(left.currency)
        if (left.is_positive() and self.rollover not in {Rollover.UNUSED, Rollover.BOTH}) or (
            left.is_negative() and self.rollover not in {Rollover.OVERSPENT, Rollover.BOTH}
        ):
            return zero
        if self.cap is not None and abs(left) > self.cap:
            return -self.cap if left.is_negative() else self.cap
        return left


@dataclass(frozen=True, slots=True)
class Line:
    line_id: UUID  # stays the same when the plan changes, so what rolled over stays with it
    category_ids: frozenset[UUID]
    planned: Money
    carry: Carry = Carry()


@dataclass(frozen=True, slots=True)
class Filter:
    """Narrows the whole budget. An empty set filters nothing."""

    account_ids: frozenset[UUID] = frozenset()
    tags: frozenset[str] = frozenset()
    merchant_keys: frozenset[str] = frozenset()
    without_tags: frozenset[str] = frozenset()
    business: bool = False  # business and rental-property rows count too
    by_hand: bool = False  # only rows someone added


@dataclass(frozen=True, slots=True)
class Plan:
    total: Money
    lines: tuple[Line, ...] = ()
    filter: Filter = Filter()
    thresholds: tuple[int, ...] = (80, 100)  # percent, ascending
    rest: Carry = Carry()  # of Everything else

    def __post_init__(self) -> None:
        seen: set[UUID] = set()
        for line in self.lines:
            if seen & line.category_ids:
                raise ValueError("a category is in two lines")
            seen |= line.category_ids
        if self.rest_planned.is_negative():
            raise ValueError("the lines add up to more than the total")

    @property
    def rest_planned(self) -> Money:
        return self.total - sum_money((x.planned for x in self.lines), self.total.currency)


@dataclass(frozen=True, slots=True)
class PlanVersion:
    version: int
    applies_from: date  # the first day of a period
    only: bool  # that period only
    plan: Plan

    def applies(self, start: date) -> bool:
        return self.applies_from == start if self.only else self.applies_from <= start


@dataclass(frozen=True, slots=True)
class Pick:
    """A person's word on one transaction in one budget."""

    included: bool
    count_on: date | None = None  # the day whose period it counts in


@dataclass(frozen=True, slots=True)
class Budget:
    schedule: Schedule
    versions: tuple[PlanVersion, ...]
    picks: Mapping[UUID, Pick] = field(default_factory=dict[UUID, Pick])

    def __post_init__(self) -> None:
        if not any(not v.only and v.applies_from <= self.schedule.start_on for v in self.versions):
            raise ValueError("a budget needs a plan from its first day")

    def plan(self, start: date) -> Plan:
        """The plan of the period that starts then: the newest version that applies to it.
        Before the budget began that is its first plan."""
        start = max(start, self.schedule.start_on)
        return max((v for v in self.versions if v.applies(start)), key=lambda v: v.version).plan


@dataclass(frozen=True)  # no slots: `fingerprint` is kept, as many budgets read the same rows
class Item:
    """One split of one current transaction, signed like the ledger: money out is negative."""

    txn_id: UUID
    line_no: int
    day: date
    amount: Money
    category_id: UUID
    group: str
    unsorted: bool = False  # nobody and nothing gave it a category yet
    pending: bool = False
    business: bool = False  # marked business, or belongs to a rental property
    account_id: UUID | None = None
    merchant_key: str | None = None
    tags: frozenset[str] = frozenset()

    @property
    def spent(self) -> Money:
        return -self.amount

    @cached_property
    def fingerprint(self) -> str:
        """Everything about the row, for the inputs hash."""
        return (
            f"{self.txn_id}:{self.line_no}:{self.day}:{self.amount.amount_minor}:"
            f"{self.category_id}:{self.group}:{self.unsorted:d}{self.pending:d}{self.business:d}:"
            f"{self.account_id}:{self.merchant_key}:{'|'.join(sorted(self.tags))}"
        )


type Parents = Mapping[UUID, UUID | None]


@dataclass(frozen=True, slots=True)
class Placed:
    item: Item
    period: int
    line_id: UUID | None  # None: Everything else


def _passes(item: Item, flt: Filter) -> bool:
    return (
        not flt.by_hand
        and (not flt.account_ids or item.account_id in flt.account_ids)
        and (not flt.tags or bool(flt.tags & item.tags))
        and (not flt.merchant_keys or item.merchant_key in flt.merchant_keys)
        and not flt.without_tags & item.tags
        and (flt.business or not item.business)
    )


class _Matcher:
    """Which line of one plan a row lands on."""

    def __init__(self, plan: Plan, parents: Parents) -> None:
        self.plan = plan
        self._parents = parents
        self._lines = {c: x.line_id for x in plan.lines for c in x.category_ids}

    def line(self, category: UUID) -> UUID | None:
        """A line on the category itself wins over one on its parent."""
        found = self._lines.get(category)
        parent = self._parents.get(category)
        return found if found is not None or parent is None else self._lines.get(parent)

    def place(self, item: Item, pick: Pick | None) -> tuple[bool, UUID | None]:
        """(does it count, on which line)"""
        line = self.line(item.category_id)
        allowed = (
            item.group in SPENDING
            or (item.group in BY_LINE and line is not None)
            or (item.group == "business" and self.plan.filter.business)
        )
        if not allowed or (item.unsorted and item.amount.is_positive()):
            return False, None
        wanted = pick.included if pick is not None else _passes(item, self.plan.filter)
        return wanted, line


class _Sorter:
    def __init__(self, budget: Budget, parents: Parents) -> None:
        self.budget = budget
        self._parents = parents
        self._by_period: dict[int, _Matcher] = {}
        self._by_day: dict[date, int | None] = {}

    def matcher(self, n: int) -> _Matcher:
        """For period `n` of the budget, with the plan that applies to it."""
        found = self._by_period.get(n)
        if found is None:
            plan = self.budget.plan(self.budget.schedule.period(n).start)
            found = self._by_period[n] = _Matcher(plan, self._parents)
        return found

    def _index(self, item: Item, pick: Pick | None) -> int | None:
        schedule = self.budget.schedule
        day = pick.count_on if pick is not None and pick.count_on is not None else item.day
        if schedule.type is PeriodType.EVENT:
            # A trip's flight is bought months ahead: a tag or a person's choice puts it in the
            # event whatever its date. A category alone only counts between the dates.
            named = pick is not None or bool(
                self.budget.plan(schedule.start_on).filter.tags & item.tags
            )
            return 0 if named else schedule.index(day)
        if day not in self._by_day:
            self._by_day[day] = schedule.index(day)
        return self._by_day[day]

    def sort(self, items: Iterable[Item]) -> Iterator[Placed]:
        for item in items:
            pick = self.budget.picks.get(item.txn_id)
            n = self._index(item, pick)
            if n is None:
                continue
            counts, line = self.matcher(n).place(item, pick)
            if counts:
                yield Placed(item, n, line)


def place(budget: Budget, items: Iterable[Item], parents: Parents) -> list[Placed]:
    """The rows that count in the budget, each with its period and line; the rest are left out."""
    return sorted(
        _Sorter(budget, parents).sort(items),
        key=lambda p: (p.item.day, p.item.txn_id, p.item.line_no),
    )


class Status(StrEnum):
    ON_TRACK = "on_track"
    NEAR = "near"
    HEADING_OVER = "heading_over"
    OVER = "over"


@dataclass(frozen=True, slots=True)
class Figures:
    """One line, Everything else, or the whole budget, in one period."""

    planned: Money
    carried_in: Money
    spent: Money
    pending: Money
    projected: Money | None
    status: Status
    threshold: int | None  # the highest threshold reached

    @property
    def available(self) -> Money:
        return self.planned + self.carried_in

    @property
    def remaining(self) -> Money:
        return self.available - self.spent

    @property
    def used_pct(self) -> int | None:
        """Whole percent, half up; None when there is nothing to use."""
        if not self.available.is_positive():
            return None
        share = Decimal(self.spent.amount_minor * 100) / Decimal(self.available.amount_minor)
        return int(share.to_integral_value(ROUND_HALF_UP))


@dataclass(frozen=True, slots=True)
class PeriodView:
    index: int
    period: Period
    plan: Plan
    total: Figures
    lines: tuple[tuple[UUID, Figures], ...]
    rest: Figures
    days_elapsed: int
    history_periods: int  # what the projection is based on; 0: there is none
    unsorted_count: int
    unsorted: Money

    @property
    def early_estimate(self) -> bool:
        return 0 < self.history_periods < FULL_HISTORY


def first_day_needed(budget: Budget, n: int) -> date:
    """The earliest day `evaluate` needs rows from for period `n`. Besides those it needs the
    picked rows, and for an event the tagged ones, of any day."""
    schedule = budget.schedule
    if schedule.type is PeriodType.EVENT:
        return schedule.start_on
    carries = any(
        c.rollover is not Rollover.NONE
        for v in budget.versions
        for c in (v.plan.rest, *(x.carry for x in v.plan.lines))
    )
    oldest = schedule.period(min(schedule.earlier(n))).start
    return min(oldest, schedule.start_on) if carries else oldest


def _usual(amounts: Sequence[Money]) -> Money:
    """The median of enough periods, the average of a few."""
    if len(amounts) < FULL_HISTORY:
        middle = list(amounts)
    else:
        ordered, half = sorted(amounts), len(amounts) // 2
        middle = [ordered[half]] if len(amounts) % 2 else ordered[half - 1 : half + 1]
    total = sum_money(middle, amounts[0].currency)
    return total.scale(Decimal(1) / Decimal(len(middle)), Rounding.HALF_EVEN)


def _covered(counts: Mapping[int, int], candidates: Sequence[int]) -> list[int]:
    busiest = max((counts.get(n, 0) for n in candidates), default=0)
    return [n for n in candidates if counts.get(n, 0) * COVERAGE >= busiest > 0]


type _Sums = defaultdict[UUID | None, Money]


class _Evaluation:
    def __init__(
        self,
        budget: Budget,
        items: Sequence[Item],
        parents: Parents,
        as_of: date,
        history_from: date | None,
    ) -> None:
        self.budget, self.items, self.as_of = budget, items, as_of
        self.history_from = history_from
        self.currency: Currency = budget.versions[0].plan.total.currency
        self.sorter = _Sorter(budget, parents)
        self.by_period: defaultdict[int, list[Placed]] = defaultdict(list)
        for p in self.sorter.sort(items):
            if p.item.amount.currency != self.currency:
                raise CurrencyMismatchError("budget rows are in the budget's currency")
            self.by_period[p.period].append(p)

    def sums(self, rows: Iterable[tuple[UUID | None, Money]]) -> _Sums:
        out: _Sums = defaultdict(lambda: Money.zero(self.currency))
        for line, amount in rows:
            out[line] += amount
        return out

    def spent(self, n: int, *, pending: bool) -> _Sums:
        """Period `n` per line. Added up in minor units, as this runs over every row."""
        minor: defaultdict[UUID | None, int] = defaultdict(int)
        for p in self.by_period[n]:
            if p.item.pending is pending:
                minor[p.line_id] -= p.item.amount.amount_minor
        return self.sums((line, Money(m, self.currency)) for line, m in minor.items())

    def carried(self, upto: int) -> dict[int, _Sums]:
        """What each period starts with, per line. A line that is gone takes its money along."""
        schedule, start = self.budget.schedule, self.sums(())
        out = {0: start}
        for n in range(upto):
            plan = self.budget.plan(schedule.period(n).start)
            spent = self.spent(n, pending=False)
            kept = {x.line_id for x in self.budget.plan(schedule.period(n + 1).start).lines}
            left: list[tuple[UUID | None, Money, Carry]] = [
                (x.line_id, x.planned, x.carry) for x in plan.lines if x.line_id in kept
            ]
            left.append((None, plan.rest_planned, plan.rest))
            start = self.sums(
                (line, carry.of(planned + start[line] - spent[line]))
                for line, planned, carry in left
            )
            out[n + 1] = start
        return out

    def usual_rest(self, n: int, plan: Plan) -> tuple[int, dict[UUID | None, Money], Money]:
        """(periods used, usual spending after today per line, the same for the whole budget)"""
        schedule, zero = self.budget.schedule, Money.zero(self.currency)
        if self.history_from is None:
            return 0, {}, zero
        offset = self.as_of - schedule.period(n).start
        shapes = {
            k: p
            for k in schedule.earlier(n)
            if (p := schedule.period(k)).start >= self.history_from
        }
        counts: defaultdict[int, int] = defaultdict(int)
        after: defaultdict[int, list[tuple[UUID | None, Money]]] = defaultdict(list)
        matcher = self.sorter.matcher(n)
        oldest = min((p.start for p in shapes.values()), default=self.as_of)
        for item in self.items:
            if item.day < oldest:
                continue
            k = next((k for k, p in shapes.items() if p.has(item.day)), None)
            if k is None:
                continue
            counts[k] += 1
            counted, line = matcher.place(item, self.budget.picks.get(item.txn_id))
            if counted and item.day > shapes[k].start + offset:
                after[k].append((line, item.spent))
        used = _covered(counts, list(shapes))
        if not used:
            return 0, {}, zero
        sums = {k: self.sums(after[k]) for k in used}
        lines = [*(x.line_id for x in plan.lines), None]
        return (
            len(used),
            {line: max(zero, _usual([sums[k][line] for k in used])) for line in lines},
            max(zero, _usual([sum_money(sums[k].values(), self.currency) for k in used])),
        )

    def figures(
        self, plan: Plan, planned: Money, carried: Money, spent: Money, pending: Money,
        usual: Money | None,
    ) -> Figures:  # fmt: skip
        projected = spent + pending + usual if usual is not None else None
        available = planned + carried
        reached = [
            t
            for t in plan.thresholds
            if spent.is_positive() and spent.amount_minor * 100 >= t * available.amount_minor
        ]
        if spent.is_positive() and spent > available:
            status = Status.OVER
        elif projected is not None and projected.is_positive() and projected > available:
            status = Status.HEADING_OVER
        else:
            status = Status.NEAR if reached else Status.ON_TRACK
        return Figures(
            planned, carried, spent, pending, projected, status, max(reached, default=None)
        )

    def view(self, n: int, carried: _Sums) -> PeriodView:
        period = self.budget.schedule.period(n)
        plan = self.budget.plan(period.start)
        rows = self.by_period[n]
        spent, pending = self.spent(n, pending=False), self.spent(n, pending=True)
        used, usual, usual_total = (
            self.usual_rest(n, plan)
            if period.has(self.as_of)
            else (0, dict[UUID | None, Money](), Money.zero(self.currency))
        )

        def one(line: UUID | None, planned: Money) -> Figures:
            return self.figures(
                plan, planned, carried[line], spent[line], pending[line], usual.get(line)
            )

        lines = tuple((x.line_id, one(x.line_id, x.planned)) for x in plan.lines)
        rest = one(None, plan.rest_planned)
        unsorted = [p.item for p in rows if p.item.unsorted]
        every = [f for _, f in lines] + [rest]
        total = self.figures(
            plan,
            plan.total,
            sum_money((f.carried_in for f in every), self.currency),
            sum_money((f.spent for f in every), self.currency),
            sum_money((f.pending for f in every), self.currency),
            usual_total if used else None,
        )
        return PeriodView(
            index=n,
            period=period,
            plan=plan,
            total=total,
            lines=lines,
            rest=rest,
            days_elapsed=min(max((self.as_of - period.start).days + 1, 0), period.days),
            history_periods=used,
            unsorted_count=len({i.txn_id for i in unsorted}),
            unsorted=sum_money((i.spent for i in unsorted), self.currency),
        )


def evaluate(
    budget: Budget,
    items: Sequence[Item],
    parents: Parents,
    *,
    as_of: date,
    history_from: date | None,
    periods: Sequence[int],
) -> EngineResult[tuple[PeriodView, ...]]:
    """The asked periods. `items` are the household's spending rows from `first_day_needed` on,
    `history_from` the day its ledger begins. Only the period with `as_of` gets a projection."""
    run = _Evaluation(budget, items, parents, as_of, history_from)
    carried = run.carried(max(periods, default=0))
    views = tuple(run.view(n, carried[n]) for n in periods)
    inputs = {
        "schedule": budget.schedule,
        "versions": budget.versions,
        "picks": {str(k): v for k, v in budget.picks.items()},
        "parents": {str(k): v for k, v in parents.items()},
        "items": sorted(i.fingerprint for i in items),
        "as_of": as_of,
        "history_from": history_from,
        "periods": list(periods),
    }
    return EngineResult[tuple[PeriodView, ...]].of(
        views, engine_version=ENGINE_VERSION, inputs=inputs
    )


@dataclass(frozen=True, slots=True)
class Suggestion:
    """Usual spending in a full month, to start a first budget from."""

    months: int
    total: Money
    categories: tuple[tuple[UUID, Money], ...]  # largest first; none at or below zero


def suggest(
    items: Sequence[Item], currency: Currency, *, as_of: date, history_from: date | None
) -> EngineResult[Suggestion]:
    """The median month of up to six full calendar months before this one (M1.9 §3.3)."""
    months = Schedule(PeriodType.MONTHLY, as_of.replace(day=1))
    shapes = {
        n: p for n in months.earlier(0) if (p := months.period(n)).start >= (history_from or as_of)
    }
    counts: defaultdict[int, int] = defaultdict(int)
    sums: dict[int, defaultdict[UUID, Money]] = {
        n: defaultdict(lambda: Money.zero(currency)) for n in shapes
    }
    spending = [
        i
        for i in items
        if i.group in SPENDING and not i.business and not (i.unsorted and i.amount.is_positive())
    ]
    for item in spending:
        n = next((n for n, p in shapes.items() if p.has(item.day)), None)
        if n is not None:
            counts[n] += 1
            sums[n][item.category_id] += item.spent
    used = _covered(counts, list(shapes))
    usual = {
        c: _usual([sums[n][c] for n in used]) for c in sorted({i.category_id for i in spending})
    } if used else {}  # fmt: skip
    value = Suggestion(
        months=len(used),
        total=_usual([sum_money(sums[n].values(), currency) for n in used])
        if used
        else Money.zero(currency),
        categories=tuple(
            sorted(
                ((c, m) for c, m in usual.items() if m.is_positive()),
                key=lambda x: (-x[1].amount_minor, x[0]),
            )
        ),
    )
    inputs = {
        "items": sorted(f"{i.txn_id}:{i.line_no}:{i.day}:{i.amount.amount_minor}:{i.category_id}"
                        for i in spending),
        "as_of": as_of,
        "history_from": history_from,
    }  # fmt: skip
    return EngineResult[Suggestion].of(value, engine_version=ENGINE_VERSION, inputs=inputs)
