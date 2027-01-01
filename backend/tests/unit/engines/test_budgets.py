"""The budget engine, case by case (docs/specs/M1.9.md §3)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from uuid import UUID

import pytest

from dollarguru.core.currency import CAD, USD
from dollarguru.core.errors import CurrencyMismatchError
from dollarguru.core.money import Money
from dollarguru.engines.budgets import (
    Budget,
    Carry,
    Filter,
    Item,
    Line,
    Period,
    PeriodType,
    PeriodView,
    Pick,
    Plan,
    PlanVersion,
    Rollover,
    Schedule,
    Status,
    evaluate,
    first_day_needed,
    place,
    suggest,
)

FOOD, GROCERIES, DINING, GIFTS, TFSA, UNSORTED, RENTAL = (UUID(int=n) for n in range(1, 8))
PARENTS = {GROCERIES: FOOD, DINING: FOOD, FOOD: None, GIFTS: None}
L1, L2 = UUID(int=101), UUID(int=102)
MONTHLY = Schedule(PeriodType.MONTHLY, date(2026, 11, 1))


def cad(value: str) -> Money:
    return Money.of(value, CAD)


_n = iter(range(1000, 10_000))


def row(day: date, amount: str, category: UUID = GROCERIES, **more: object) -> Item:
    group = {TFSA: "savings", RENTAL: "business", FOOD: "essential", GROCERIES: "essential"}
    base: dict[str, object] = {
        "txn_id": UUID(int=next(_n)),
        "line_no": 1,
        "day": day,
        "amount": cad(amount),
        "category_id": category,
        "group": group.get(category, "discretionary"),
        "unsorted": category == UNSORTED,
    }
    return Item(**{**base, **more})  # type: ignore[arg-type]


def budget(plan: Plan, schedule: Schedule = MONTHLY, **picks: object) -> Budget:
    return Budget(schedule, (PlanVersion(1, schedule.start_on, False, plan),), **picks)  # type: ignore[arg-type]


def see(
    b: Budget, items: list[Item], as_of: date, n: int = 0, history: date | None = None
) -> PeriodView:
    result = evaluate(b, items, PARENTS, as_of=as_of, history_from=history, periods=[n])
    assert result.engine_version == "budgets/1"
    return result.value[0]


def test_rows_are_in_the_budgets_currency() -> None:
    foreign = replace(row(date(2026, 11, 5), "-1"), amount=Money.of("-1", USD))
    with pytest.raises(CurrencyMismatchError):
        see(budget(Plan(cad("10"))), [foreign], date(2026, 11, 5))


# ───────────── periods


T = PeriodType


@pytest.mark.parametrize(
    ("kind", "start", "second", "n", "expected"),
    [
        (T.MONTHLY, "2026-11-01", None, 1, ("2026-12-01", "2026-12-31")),
        (T.MONTHLY, "2027-01-31", None, 1, ("2027-02-28", "2027-03-30")),
        (T.MONTHLY, "2028-01-31", None, 1, ("2028-02-29", "2028-03-30")),
        (T.QUARTERLY, "2026-11-01", None, 1, ("2027-02-01", "2027-04-30")),
        (T.ANNUAL, "2028-02-29", None, 1, ("2029-02-28", "2030-02-27")),
        (T.BIWEEKLY, "2026-12-04", None, 2, ("2027-01-01", "2027-01-14")),
        (T.SEMIMONTHLY, "2027-01-15", 31, 3, ("2027-02-28", "2027-03-14")),
        (T.SEMIMONTHLY, "2027-01-15", 1, 1, ("2027-02-01", "2027-02-14")),
    ],
)
def test_period_shapes(
    kind: PeriodType, start: str, second: int | None, n: int, expected: tuple[str, str]
) -> None:
    schedule = Schedule(kind, date.fromisoformat(start), second_day=second)
    period = schedule.period(n)
    assert (str(period.start), str(period.end)) == expected
    assert schedule.index(period.start) == schedule.index(period.end) == n


def test_a_budget_ends() -> None:
    s = Schedule(PeriodType.MONTHLY, date(2026, 11, 1), end_on=date(2026, 12, 15))
    assert s.period(1) == Period(date(2026, 12, 1), date(2026, 12, 15))
    assert s.index(date(2026, 12, 16)) is None
    assert s.index(date(2026, 10, 31)) is None
    assert [s.nearest(date(2026, m, 1)) for m in (1, 11, 12)] == [0, 0, 1]
    assert s.nearest(date(2030, 1, 1)) == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"type": PeriodType.EVENT},
        {"type": PeriodType.MONTHLY, "end_on": date(2026, 10, 31)},
        {"type": PeriodType.SEMIMONTHLY},
        {"type": PeriodType.MONTHLY, "second_day": 15},
        {"type": PeriodType.SEMIMONTHLY, "second_day": 1},
        {"type": PeriodType.SEMIMONTHLY, "second_day": 32},
        {"type": PeriodType.SEMIMONTHLY, "second_day": 31, "start_on": date(2026, 11, 28)},
    ],
)
def test_impossible_schedules(bad: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r"."):
        Schedule(**{"start_on": date(2026, 11, 1), **bad})  # type: ignore[arg-type]


def test_impossible_plans() -> None:
    line = Line(L1, frozenset({FOOD}), cad("10"))
    with pytest.raises(ValueError, match="two lines"):
        Plan(cad("100"), (line, Line(L2, frozenset({FOOD}), cad("1"))))
    with pytest.raises(ValueError, match="more than the total"):
        Plan(cad("9"), (line,))
    with pytest.raises(ValueError, match="first day"):
        Budget(MONTHLY, (PlanVersion(1, date(2026, 12, 1), False, Plan(cad("1"))),))


# ───────────── what counts


NOV = date(2026, 11, 10)


def test_what_counts_and_on_which_line() -> None:
    plan = Plan(
        cad("1000"),
        (Line(L1, frozenset({FOOD}), cad("300")), Line(L2, frozenset({DINING, TFSA}), cad("200"))),
    )
    items = [
        row(NOV, "-50.00"),  # a child of Food
        row(NOV, "-20.00", DINING),  # its own line wins over Food's
        row(NOV, "20.00", GROCERIES),  # a refund
        row(NOV, "-5.00", GIFTS),
        row(NOV, "-7.00", UNSORTED),
        row(NOV, "900.00", UNSORTED),  # money in nobody sorted must not hide spending
        row(NOV, "-100.00", TFSA),  # savings with a line
        row(NOV, "-100.00", UUID(int=50), group="savings"),  # and without
        row(NOV, "-100.00", UUID(int=51), group="transfer"),
        row(NOV, "4000.00", UUID(int=52), group="income"),
        row(NOV, "-30.00", RENTAL),
        row(NOV, "-30.00", GROCERIES, business=True),
        row(NOV, "-3.00", GIFTS, pending=True),
    ]
    v = see(budget(plan), items, NOV)
    assert {k: f.spent for k, f in v.lines} == {L1: cad("30"), L2: cad("120")}
    assert (v.rest.planned, v.rest.spent, v.rest.pending) == (cad("500"), cad("12"), cad("3"))
    assert (v.total.spent, v.total.remaining) == (cad("162"), cad("838"))
    assert (v.unsorted_count, v.unsorted) == (1, cad("7"))
    with_business = Plan(cad("1000"), filter=Filter(business=True))
    assert see(budget(with_business), items[-3:-1], NOV).total.spent == cad("60")


def test_filters_and_picks() -> None:
    visa = UUID(int=60)
    a = row(NOV, "-1.00", account_id=visa, tags=frozenset({"trip"}), merchant_key="sys:air")
    b = row(NOV, "-2.00", tags=frozenset({"trip", "work"}))
    c = row(NOV, "-4.00")
    for flt, spent in [
        (Filter(account_ids=frozenset({visa})), "1"),
        (Filter(tags=frozenset({"trip"})), "3"),
        (Filter(merchant_keys=frozenset({"sys:air"})), "1"),
        (Filter(tags=frozenset({"trip"}), without_tags=frozenset({"work"})), "1"),
        (Filter(by_hand=True), "0"),
    ]:
        assert see(budget(Plan(cad("10"), filter=flt)), [a, b, c], NOV).total.spent == cad(spent)
    picks = {a.txn_id: Pick(False), c.txn_id: Pick(True, date(2026, 12, 3))}
    b_ = budget(Plan(cad("10"), filter=Filter(tags=frozenset({"trip"}))), picks=picks)
    assert see(b_, [a, b, c], NOV).total.spent == cad("2")
    assert see(b_, [a, b, c], NOV, 1).total.spent == cad("4")


def test_an_event_takes_tagged_and_picked_rows_of_any_date() -> None:
    trip = Schedule(PeriodType.EVENT, date(2026, 11, 5), date(2026, 11, 15))
    assert (trip.earlier(0), trip.index(NOV)) == ([], 0)
    early, tagged = date(2026, 3, 1), frozenset({"japan"})
    rows = [row(early, "-9.00", tags=tagged), row(NOV, "-1.00", tags=tagged), row(early, "-5.00")]
    by_tag = budget(Plan(cad("50"), filter=Filter(tags=tagged)), trip)
    assert see(by_tag, rows, NOV).total.spent == cad("10")
    assert first_day_needed(by_tag, 0) == trip.start_on
    by_date = budget(Plan(cad("50")), trip, picks={rows[2].txn_id: Pick(True)})
    v = see(by_date, rows, NOV, history=date(2020, 1, 1))
    assert v.total.spent == cad("6")
    assert v.total.projected is None
    assert [p.item.amount for p in place(by_date, rows, PARENTS)] == [cad("-5"), cad("-1")]


# ───────────── changes and rollover


def test_each_period_keeps_the_plan_it_had() -> None:
    dec, jan = date(2026, 12, 1), date(2027, 1, 1)
    b = Budget(
        MONTHLY,
        (
            PlanVersion(1, date(2026, 11, 1), False, Plan(cad("100"))),
            PlanVersion(2, dec, True, Plan(cad("650"))),
            PlanVersion(3, jan, False, Plan(cad("120"))),
        ),
    )
    views = evaluate(b, [], PARENTS, as_of=jan, history_from=None, periods=[0, 1, 2, 3]).value
    assert [v.total.planned for v in views] == [cad(x) for x in ("100", "650", "120", "120")]
    assert [v.days_elapsed for v in views] == [30, 31, 1, 0]


@pytest.mark.parametrize(
    ("carry", "spent", "expected"),
    [
        (Carry(), "60", "0"),
        (Carry(Rollover.UNUSED), "60", "40"),
        (Carry(Rollover.UNUSED), "160", "0"),
        (Carry(Rollover.UNUSED, cad("25")), "60", "25"),
        (Carry(Rollover.OVERSPENT), "60", "0"),
        (Carry(Rollover.OVERSPENT, cad("25")), "160", "-25"),
        (Carry(Rollover.BOTH), "160", "-60"),
        (Carry(Rollover.BOTH), "100", "0"),
    ],
)
def test_rollover(carry: Carry, spent: str, expected: str) -> None:
    plan = Plan(cad("500"), (Line(L1, frozenset({GROCERIES}), cad("100"), carry),))
    b = budget(plan)
    v = see(b, [row(NOV, f"-{spent}")], date(2026, 12, 5), 1)
    assert v.lines[0][1].carried_in == v.total.carried_in == cad(expected)
    assert v.total.available == cad("500") + cad(expected)


def test_rollover_builds_up_and_leaves_with_its_line() -> None:
    line = Line(L1, frozenset({GROCERIES}), cad("100"), Carry(Rollover.UNUSED))
    plan = Plan(cad("300"), (line,), rest=Carry(Rollover.UNUSED))
    b = Budget(
        MONTHLY,
        (
            PlanVersion(1, MONTHLY.start_on, False, plan),
            PlanVersion(2, date(2027, 2, 1), False, Plan(cad("300"), rest=plan.rest)),
        ),
    )
    views = evaluate(
        b, [], PARENTS, as_of=NOV, history_from=None, periods=[0, 1, 2, 3]
    ).value  # fmt: skip
    assert [v.total.carried_in for v in views] == [cad(x) for x in ("0", "300", "600", "600")]
    assert first_day_needed(b, 30) == MONTHLY.start_on
    assert first_day_needed(budget(Plan(cad("1"))), 30) == date(2028, 11, 1)


# ───────────── projection and status


def history(amounts: list[str], day: int = 20) -> list[Item]:
    """One early and one late purchase in each month before December 2026, newest first."""
    out: list[Item] = []
    for k, amount in enumerate(amounts):
        month = 11 - k
        out += [row(date(2026, month, 2), "-500.00"), row(date(2026, month, day), f"-{amount}")]
    return out


DEC = Schedule(PeriodType.MONTHLY, date(2026, 12, 1))
TODAY = date(2026, 12, 12)


@pytest.mark.parametrize(
    ("amounts", "periods", "projected", "early"),
    [
        ([], 0, None, False),
        (["10"], 1, "60.00", True),
        (["10", "15"], 2, "62.50", True),
        (["10", "15", "900"], 3, "65.00", False),
        (["10", "15", "900", "20"], 4, "67.50", False),
    ],
)
def test_projection(amounts: list[str], periods: int, projected: str | None, early: bool) -> None:
    rows = [*history(amounts), row(TODAY, "-40.00"), row(TODAY, "-10.00", pending=True)]
    v = see(budget(Plan(cad("100")), DEC), rows, TODAY, history=date(2026, 1, 1))
    assert v.total.projected == (cad(projected) if projected else None)
    assert (v.history_periods, v.early_estimate, v.days_elapsed) == (periods, early, 12)


def test_thin_months_are_not_history() -> None:
    """A month from before an account was connected holds a stray row, not usual spending."""
    busy = [row(date(2026, 11, d), "-10.00") for d in range(1, 31)]
    stray = [row(date(2026, m, 20), "-900.00") for m in (7, 8, 9)]
    b = budget(Plan(cad("100")), DEC)
    v = see(b, [*busy, *stray], TODAY, history=date(2026, 1, 1))
    assert (v.history_periods, v.total.projected) == (1, cad("180"))
    assert see(b, busy, TODAY, history=date(2026, 11, 2)).history_periods == 0


def test_twice_a_month_compares_the_same_half() -> None:
    s = Schedule(PeriodType.SEMIMONTHLY, date(2026, 12, 1), second_day=15)
    rows = [row(date(2026, 11, 10), "-700.00"), row(date(2026, 11, 20), "-30.00")]
    v = see(budget(Plan(cad("800")), s), rows, date(2026, 12, 16), 1, date(2026, 1, 1))
    assert v.total.projected == cad("30")


def test_an_annual_budget_compares_with_last_year() -> None:
    s = Schedule(PeriodType.ANNUAL, date(2026, 1, 1))
    rows = [row(date(2025, 12, 20), "-300.00"), row(date(2025, 3, 1), "-50.00")]
    b = budget(Plan(cad("200")), s)
    v = see(b, rows, TODAY, history=date(2024, 12, 1))
    assert (v.total.projected, v.total.status) == (cad("300"), Status.HEADING_OVER)
    assert first_day_needed(b, 0) == date(2025, 1, 1)


@pytest.mark.parametrize(
    ("spent", "pct", "status", "threshold"),
    [
        ("0", 0, Status.ON_TRACK, None),
        ("79.99", 80, Status.ON_TRACK, None),
        ("74.50", 75, Status.ON_TRACK, None),
        ("80.00", 80, Status.NEAR, 80),
        ("100.00", 100, Status.NEAR, 100),
        ("100.01", 100, Status.OVER, 100),
    ],
)
def test_status(spent: str, pct: int, status: Status, threshold: int | None) -> None:
    v = see(budget(Plan(cad("100"))), [row(NOV, f"-{spent}")], NOV)
    assert (v.total.used_pct, v.total.status, v.total.threshold) == (pct, status, threshold)


def test_nothing_left_to_use() -> None:
    plan = Plan(cad("0"))
    quiet = see(budget(plan), [], NOV).total
    assert (quiet.used_pct, quiet.status) == (None, Status.ON_TRACK)
    assert see(budget(plan), [row(NOV, "-1.00")], NOV).total.status is Status.OVER
    assert see(budget(plan), [row(NOV, "1.00")], NOV).total.status is Status.ON_TRACK


# ───────────── a first budget


def test_suggestions() -> None:
    rows = [
        *(row(date(2026, m, 3), "-100.00") for m in (9, 10, 11)),
        *(row(date(2026, m, 3), "-30.00", DINING) for m in (9, 10)),
        row(date(2026, 9, 4), "-500.00", GIFTS),
        row(date(2026, 11, 4), "800.00", UNSORTED),
        row(TODAY, "-999.00"),
    ]
    found = suggest(rows, CAD, as_of=TODAY, history_from=date(2026, 9, 1)).value
    assert (found.months, found.total) == (3, cad("130"))
    assert found.categories == ((GROCERIES, cad("100")), (DINING, cad("30")))
    nothing = suggest([], CAD, as_of=TODAY, history_from=None).value
    assert (nothing.months, nothing.total, nothing.categories) == (0, cad("0"), ())
