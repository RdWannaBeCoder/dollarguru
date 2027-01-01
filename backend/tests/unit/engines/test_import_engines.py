"""date_formats, statement_checks and the 35-day file window in freshness (M1.2)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from dollarguru.core.currency import CAD, USD
from dollarguru.core.errors import CurrencyMismatchError
from dollarguru.core.money import Money
from dollarguru.engines import date_formats, freshness
from dollarguru.engines.statement_checks import (
    Check,
    Gic,
    Investments,
    Position,
    Row,
    Statement,
    Verdict,
    check,
)

AS_OF = date(2026, 12, 20)


def cad(minor: int) -> Money:
    return Money(minor, CAD)


# ------------------------------------------------------------------------- date_formats


def test_unambiguous_formats_are_chosen() -> None:
    assert date_formats.detect(["2026-12-03", "2026-11-30"], AS_OF).value.chosen == "YYYY-MM-DD"
    assert date_formats.detect(["2026/12/03"], AS_OF).value.chosen == "YYYY/MM/DD"
    assert date_formats.detect(["20261203"], AS_OF).value.chosen == "YYYYMMDD"
    assert date_formats.detect(["11/25/2026", "12/3/2026"], AS_OF).value.chosen == "MM/DD/YYYY"
    assert date_formats.detect(["25/11/2026", "3/12/2026"], AS_OF).value.chosen == "DD/MM/YYYY"
    assert date_formats.detect(["03-Dec-2026", "1 Sept 2026"], AS_OF).value.chosen == (
        "DD-Mon-YYYY"
    )
    assert date_formats.detect(["Dec 3, 2026", "Nov 30 2026"], AS_OF).value.chosen == (
        "Mon DD, YYYY"
    )


def test_ambiguous_days_ask_instead_of_guessing() -> None:
    result = date_formats.detect(["03/04/2026", "11/12/2026"], AS_OF)
    assert result.value.candidates == ("MM/DD/YYYY", "DD/MM/YYYY")
    assert result.value.chosen is None
    assert result.engine_version == date_formats.ENGINE_VERSION


def test_future_and_ancient_dates_rule_a_format_out() -> None:
    # Dec 21 is as_of + 1 day (time-zone slack); Dec 22 is in the future.
    assert date_formats.detect(["12/21/2026"], AS_OF).value.candidates == ("MM/DD/YYYY",)
    assert date_formats.detect(["12/22/2026"], AS_OF).value.candidates == ()
    assert date_formats.detect(["1990-01-01"], AS_OF).value.candidates == ()
    assert date_formats.detect(["", "  "], AS_OF).value.candidates == ()
    assert date_formats.detect(["not a date"], AS_OF).value.candidates == ()


def test_two_digit_years_and_month_names() -> None:
    assert date_formats.parse("03/12/26", "DD/MM/YYYY") == date(2026, 12, 3)
    assert date_formats.parse("03/12/99", "DD/MM/YYYY") == date(1999, 12, 3)
    assert date_formats.parse("3-Sep-26", "DD-Mon-YYYY") == date(2026, 9, 3)
    assert date_formats.parse("Dec. 3, 2026", "Mon DD, YYYY") == date(2026, 12, 3)
    with pytest.raises(ValueError, match="unknown month"):
        date_formats.parse("3-Foo-2026", "DD-Mon-YYYY")
    with pytest.raises(ValueError, match="does not match"):
        date_formats.parse("2026-12-03", "MM/DD/YYYY")
    with pytest.raises(KeyError):
        date_formats.parse("2026-12-03", "nope")


@given(st.dates(min_value=date(2012, 1, 1), max_value=AS_OF))
def test_every_iso_date_round_trips(d: date) -> None:
    assert date_formats.parse(d.isoformat(), "YYYY-MM-DD") == d
    detected = date_formats.detect([d.strftime("%m/%d/%Y")], AS_OF).value.candidates
    assert "MM/DD/YYYY" in detected


# ------------------------------------------------------------------------- statement_checks


def stmt(*amounts: int, **kw: object) -> Statement:
    rows = [Row(date(2026, 12, 1 + i), cad(a)) for i, a in enumerate(amounts)]
    return Statement(rows=rows, **kw)  # type: ignore[arg-type]


def test_reconciliation_pass_fail_and_not_applicable() -> None:
    ok = check(stmt(-450, 250000, opening=cad(10000), closing=cad(259550)), AS_OF).value
    assert ok.verdict(Check.RECONCILIATION) is Verdict.PASS
    assert ok.ok
    bad = check(stmt(-450, opening=cad(10000), closing=cad(9000)), AS_OF).value
    result = next(r for r in bad.results if r.check is Check.RECONCILIATION)
    assert result.verdict is Verdict.FAIL
    assert result.difference == cad(-550)
    assert not bad.ok
    assert check(stmt(-450), AS_OF).value.verdict(Check.RECONCILIATION) is Verdict.NOT_APPLICABLE


def test_running_balance_carries_rows_without_a_printed_balance() -> None:
    rows = [
        Row(date(2026, 12, 1), cad(-100)),  # no balance printed (same day as the next row)
        Row(date(2026, 12, 1), cad(-200), balance_after=cad(700)),
        Row(date(2026, 12, 2), cad(50), balance_after=cad(800)),  # wrong: should be 750
    ]
    report = check(Statement(rows, opening=cad(1000)), AS_OF).value
    result = next(r for r in report.results if r.check is Check.RUNNING_BALANCE)
    assert result.verdict is Verdict.FAIL
    assert result.failing_rows == (2,)
    no_opening = [Row(date(2026, 12, 1), cad(-100)), Row(date(2026, 12, 2), cad(5), cad(10))]
    assert check(Statement(no_opening), AS_OF).value.verdict(Check.RUNNING_BALANCE) is (
        Verdict.PASS
    )
    assert check(stmt(1), AS_OF).value.verdict(Check.RUNNING_BALANCE) is Verdict.NOT_APPLICABLE


def test_period_rejects_rows_outside_and_in_the_future() -> None:
    s = stmt(1, 2, 3, period_from=date(2026, 12, 2), period_to=date(2026, 12, 31))
    result = next(r for r in check(s, AS_OF).value.results if r.check is Check.PERIOD)
    assert result.failing_rows == (0,)
    future = Statement([Row(date(2026, 12, 25), cad(1))])
    assert check(future, AS_OF).value.verdict(Check.PERIOD) is Verdict.FAIL
    assert check(Statement([]), AS_OF).value.verdict(Check.PERIOD) is Verdict.NOT_APPLICABLE
    assert check(stmt(1), AS_OF).value.verdict(Check.PERIOD) is Verdict.PASS


def test_printed_totals() -> None:
    s = stmt(-450, -50, 1000, total_debits=cad(500), total_credits=cad(1000))
    assert check(s, AS_OF).value.verdict(Check.TOTALS) is Verdict.PASS
    only_credits = stmt(-450, 1000, total_credits=cad(999))
    result = next(r for r in check(only_credits, AS_OF).value.results if r.check is Check.TOTALS)
    assert result.verdict is Verdict.FAIL
    assert result.difference == cad(-1)
    assert check(stmt(1), AS_OF).value.verdict(Check.TOTALS) is Verdict.NOT_APPLICABLE
    only_debits = stmt(-450, 1000, total_debits=cad(450))
    assert check(only_debits, AS_OF).value.verdict(Check.TOTALS) is Verdict.PASS


def test_text_layer_flags_amounts_claude_could_not_point_to() -> None:
    rows = [
        Row(date(2026, 12, 1), cad(-100), in_text_layer=True),
        Row(date(2026, 12, 2), cad(-200), in_text_layer=False),
    ]
    result = next(
        r for r in check(Statement(rows), AS_OF).value.results if r.check is Check.TEXT_LAYER
    )
    assert (result.verdict, result.failing_rows) == (Verdict.FAIL, (1,))
    ok = [Row(date(2026, 12, 1), cad(-100), in_text_layer=True)]
    assert check(Statement(ok), AS_OF).value.verdict(Check.TEXT_LAYER) is Verdict.PASS
    assert check(stmt(1), AS_OF).value.verdict(Check.TEXT_LAYER) is Verdict.NOT_APPLICABLE


def _m(text: str) -> Money:
    return Money.of(text, CAD)


def _investment(closing: str | None = "1286.08", **parts: object) -> Statement:
    return Statement(
        rows=[Row(date(2026, 12, 3), _m("250.00"))],
        opening=_m("1000.00"),
        closing=None if closing is None else _m(closing),
        investments=Investments(**parts),  # type: ignore[arg-type]
    )


FUND = Position(_m("1236.08"), Decimal("100.123"), Decimal("12.3456"))


def test_market_value_may_move_on_an_investment_statement() -> None:
    # M1.4 §2 item 4: opening + rows never equals closing here.
    report = check(_investment(positions=[FUND], cash=_m("50.00")), AS_OF).value
    assert report.ok
    assert report.verdict(Check.RECONCILIATION) is Verdict.NOT_APPLICABLE
    assert report.verdict(Check.POSITIONS_TOTAL) is Verdict.PASS
    assert report.verdict(Check.UNIT_PRICE) is Verdict.PASS
    assert report.verdict(Check.GIC_DATES) is Verdict.NOT_APPLICABLE
    assert report.verdict(Check.TEXT_LAYER) is Verdict.NOT_APPLICABLE


def test_positions_must_add_up_to_the_cent() -> None:
    report = check(_investment("1286.09", positions=[FUND], cash=_m("50.00")), AS_OF).value
    [failed] = [r for r in report.results if r.verdict is Verdict.FAIL]
    assert (failed.check, failed.difference) == (Check.POSITIONS_TOTAL, _m("0.01"))
    for unknown in (
        _investment(None, positions=[FUND]),
        _investment(positions=[FUND, Position()]),
        _investment(cash=_m("50.00")),
    ):
        got = check(unknown, AS_OF).value
        assert got.verdict(Check.POSITIONS_TOTAL) is Verdict.NOT_APPLICABLE


@pytest.mark.parametrize(
    ("units", "price", "value", "verdict"),
    [
        ("100.123", "12.35", "1236.08", Verdict.PASS),  # 1236.52 with the price rounded to cents
        ("10", "12.30", "123.00", Verdict.PASS),
        ("100", "12", "1240.00", Verdict.PASS),  # a price printed in whole dollars
        ("100.123", "12.3456", "1263.08", Verdict.FAIL),  # digits swapped
        ("10.000", "12.3000", "1230.00", Verdict.FAIL),
    ],
)
def test_units_times_price(units: str, price: str, value: str, verdict: Verdict) -> None:
    odd = Position(_m(value), Decimal(units), Decimal(price))
    report = check(_investment(None, positions=[Position(), odd]), AS_OF).value
    [result] = [r for r in report.results if r.check is Check.UNIT_PRICE]
    assert result.verdict is verdict
    assert result.failing_positions == ((1,) if verdict is Verdict.FAIL else ())


def test_gic_dates_and_numbers_missing_from_the_text() -> None:
    good = Gic(date(2026, 12, 1), date(2028, 12, 1), in_text_layer=True)
    bad = Gic(date(2026, 12, 1), date(2026, 12, 1), in_text_layer=False)
    report = check(
        _investment(
            gics=[good, bad, Gic()],
            positions=[Position(in_text_layer=False)],
            balances_in_text=True,
        ),
        AS_OF,
    ).value
    by = {r.check: r for r in report.results}
    assert by[Check.GIC_DATES].failing_gics == (1,)
    assert by[Check.TEXT_LAYER].failing_gics == (1,)
    assert by[Check.TEXT_LAYER].failing_positions == (0,)
    good_only = check(_investment(gics=[good], balances_in_text=True), AS_OF).value
    assert good_only.verdict(Check.GIC_DATES) is Verdict.PASS
    assert good_only.verdict(Check.TEXT_LAYER) is Verdict.PASS
    misread = check(_investment(balances_in_text=False), AS_OF).value
    assert misread.verdict(Check.TEXT_LAYER) is Verdict.FAIL


def test_mixed_currencies_are_an_error() -> None:
    s = Statement([Row(date(2026, 12, 1), Money(100, USD))], opening=cad(0), closing=cad(100))
    with pytest.raises(CurrencyMismatchError):
        check(s, AS_OF)


@given(st.lists(st.integers(-(10**8), 10**8), max_size=30), st.integers(-(10**9), 10**9))
def test_a_consistent_statement_always_passes(amounts: list[int], opening: int) -> None:
    balance = opening
    rows: list[Row] = []
    for i, a in enumerate(amounts):
        balance += a
        rows.append(Row(date(2026, 1, 1) + timedelta(days=i), cad(a), balance_after=cad(balance)))
    s = Statement(rows, opening=cad(opening), closing=cad(balance))
    assert check(s, AS_OF).value.ok


# ------------------------------------------------------------------------- freshness (file window)

NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)


def test_file_only_accounts_get_a_statement_cycle() -> None:
    ten_days = NOW - timedelta(days=10)
    assert freshness.is_stale(ten_days, NOW)
    assert not freshness.is_stale(ten_days, NOW, file_only=True)
    assert freshness.is_stale(NOW - timedelta(days=36), NOW, file_only=True)
    acct = freshness.AccountBalance(
        UUID(int=1), cad(5000), ten_days, linked=True, connection_healthy=True, file_only=True
    )
    assert freshness.balance_at_risk([acct], CAD, {}, NOW).value.total == cad(0)
    old = freshness.AccountBalance(
        UUID(int=1),
        cad(5000),
        NOW - timedelta(days=40),
        linked=True,
        connection_healthy=True,
        file_only=True,
    )
    assert freshness.balance_at_risk([old], CAD, {}, NOW).value.total == cad(5000)
