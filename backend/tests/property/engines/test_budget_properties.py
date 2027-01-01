"""Properties of budgets (docs/specs/M1.9.md §8)."""

from __future__ import annotations

import random
from datetime import date, timedelta
from uuid import UUID

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from dollarguru.core.currency import CAD
from dollarguru.core.money import Money, sum_money
from dollarguru.engines.budgets import (
    Budget,
    Carry,
    Filter,
    Item,
    Line,
    PeriodType,
    Pick,
    Plan,
    PlanVersion,
    Rollover,
    Schedule,
    evaluate,
    first_day_needed,
)

pytestmark = pytest.mark.property

CATEGORIES = {
    UUID(int=1): "essential",
    UUID(int=2): "essential",
    UUID(int=3): "discretionary",
    UUID(int=4): "savings",
    UUID(int=5): "transfer",
    UUID(int=6): "income",
}
PARENTS = {UUID(int=2): UUID(int=1)}
DAYS = st.dates(date(2026, 1, 1), date(2027, 12, 31))


@st.composite
def schedules(draw: st.DrawFn) -> Schedule:
    kind = draw(st.sampled_from(list(PeriodType)))
    start = draw(DAYS)
    if kind is PeriodType.EVENT:
        return Schedule(kind, start, start + timedelta(days=draw(st.integers(0, 90))))
    second = None
    if kind is PeriodType.SEMIMONTHLY:
        second = draw(st.integers(1, 31))
        assume(second != start.day and min(second, start.day) <= 27)
    end = draw(st.none() | st.integers(0, 900).map(lambda n: start + timedelta(days=n)))
    return Schedule(kind, start, end, second)


ITEMS = st.lists(
    st.tuples(
        st.integers(1, 40), DAYS, st.integers(-90_000, 20_000),
        st.sampled_from(list(CATEGORIES)), st.booleans(), st.booleans(),
    ),
    max_size=25,
).map(
    lambda rows: [
        Item(UUID(int=t), n, d, Money(m, CAD), c, CATEGORIES[c], pending=p,
             tags=frozenset({"x"} if x else ()))
        for n, (t, d, m, c, p, x) in enumerate(rows)
    ]
)  # fmt: skip
CARRIES = st.builds(
    Carry,
    st.sampled_from(list(Rollover)),
    st.none() | st.integers(0, 50_000).map(lambda m: Money(m, CAD)),
)


@st.composite
def budgets(draw: st.DrawFn) -> Budget:
    schedule = draw(schedules())
    planned = [Money(draw(st.integers(0, 90_000)), CAD) for _ in range(2)]
    plan = Plan(
        sum_money(planned, CAD) + Money(draw(st.integers(0, 90_000)), CAD),
        (
            Line(UUID(int=101), frozenset({UUID(int=1)}), planned[0], draw(CARRIES)),
            Line(UUID(int=102), frozenset({UUID(int=3), UUID(int=4)}), planned[1], draw(CARRIES)),
        ),
        Filter(without_tags=frozenset({"x"} if draw(st.booleans()) else ())),
        rest=draw(CARRIES),
    )
    picks = draw(
        st.dictionaries(
            st.integers(1, 40).map(lambda n: UUID(int=n)),
            st.builds(Pick, st.booleans(), st.none() | DAYS),
            max_size=3,
        )
    )
    return Budget(schedule, (PlanVersion(1, schedule.start_on, False, plan),), picks)


@given(schedules())
def test_periods_have_no_gap_and_no_overlap(s: Schedule) -> None:
    count = 1 if s.type is PeriodType.EVENT else 30
    day = s.start_on
    for n in range(count):
        period = s.period(n)
        assert period.start == day
        assert period.end >= period.start
        assert s.index(period.start) == s.index(period.end) == n
        day = period.end + timedelta(days=1)
        if period.end == s.end_on:
            assert s.index(day) is None
            break
    if s.end_on is None:
        assert s.period(-1).end == s.start_on - timedelta(days=1)


@given(budgets(), ITEMS, DAYS, st.integers(0, 999))
def test_totals_add_up_and_order_does_not_matter(
    b: Budget, items: list[Item], today: date, seed: int
) -> None:
    last = b.schedule.nearest(date(2027, 12, 31))
    first = date(2026, 1, 1)
    periods = list(range(last + 1))
    result = evaluate(b, items, PARENTS, as_of=today, history_from=first, periods=periods)
    shuffled = list(items)
    random.Random(seed).shuffle(shuffled)  # noqa: S311 - a seeded shuffle
    assert result == evaluate(
        b, shuffled, PARENTS, as_of=today, history_from=first, periods=periods
    )
    plan = b.versions[0].plan
    caps = {x.line_id: x.carry for x in plan.lines} | {None: plan.rest}
    for v in result.value:
        parts = [*v.lines, (None, v.rest)]
        for name in ("planned", "carried_in", "spent", "pending", "available", "remaining"):
            assert getattr(v.total, name) == sum_money((getattr(f, name) for _, f in parts), CAD)
        for line, f in parts:
            cap = caps[line].cap
            assert cap is None or abs(f.carried_in) <= cap
            assert f.projected is None or f.projected >= f.spent + f.pending


@given(budgets(), ITEMS, DAYS)
def test_rows_before_the_first_day_needed_change_nothing(
    b: Budget, items: list[Item], today: date
) -> None:
    n = b.schedule.nearest(today)
    needed = first_day_needed(b, n)
    recent = [i for i in items if i.day >= needed or i.txn_id in b.picks]
    seen = [
        evaluate(b, rows, PARENTS, as_of=today, history_from=date(2026, 1, 1), periods=[n]).value
        for rows in (items, recent)
    ]
    assert seen[0] == seen[1]
