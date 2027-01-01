"""Checks a parsed statement must pass before it is committed (M1.2 §3.3).

Pure. The same checks run on every parser's output, including Claude's reading of an unknown
PDF, so a number the model misread shows up as a failed check rather than a wrong balance
(CLAUDE.md non-negotiable 4: the LLM never decides a number on its own).

- **reconciliation:** opening balance + every row = closing balance, to the cent.
- **running_balance:** each row's printed balance = the previous balance + the row's amount.
- **period:** every row falls inside the stated period, and nothing is dated after `as_of`.
- **totals:** the statement's printed debit and credit totals equal the rows' sums.
- **text_layer:** (Claude extraction only) every amount also appears in the PDF's own text.

An investment account's value also moves with the market, so opening + rows never equals closing.
For those accounts (M1.4 §3.5) the reconciliation, running balance and totals checks do not
apply, and these take their place:

- **positions_total:** position values plus cash = the closing value, to the cent.
- **unit_price:** units times price = the printed value, within the rounding of what is printed.
- **gic_dates:** a GIC matures after it is issued.

A check without the data it needs is `not_applicable`, never a pass.
"""

from __future__ import annotations

import decimal
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum

from dollarguru.core.decimals import CONTEXT
from dollarguru.core.engine import EngineResult
from dollarguru.core.errors import CurrencyMismatchError
from dollarguru.core.money import Money

ENGINE_VERSION = "statement_checks/2"


class Check(StrEnum):
    RECONCILIATION = "reconciliation"
    RUNNING_BALANCE = "running_balance"
    PERIOD = "period"
    TOTALS = "totals"
    TEXT_LAYER = "text_layer"
    POSITIONS_TOTAL = "positions_total"
    UNIT_PRICE = "unit_price"
    GIC_DATES = "gic_dates"


class Verdict(StrEnum):
    PASS = "pass"  # noqa: S105  # nosec B105 - not a password
    FAIL = "fail"
    NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True, slots=True)
class Row:
    posted_on: date
    amount: Money  # outflows negative
    balance_after: Money | None = None  # the statement's running balance, when printed
    in_text_layer: bool | None = None  # Claude extraction: the amount was found in the PDF text


@dataclass(frozen=True, slots=True)
class Position:
    value: Money | None = None
    units: Decimal | None = None
    price: Decimal | None = None
    in_text_layer: bool | None = None  # every number of this position was found


@dataclass(frozen=True, slots=True)
class Gic:
    issued_on: date | None = None
    matures_on: date | None = None
    in_text_layer: bool | None = None


@dataclass(frozen=True, slots=True)
class Investments:
    """What an investment statement or GIC confirmation prints besides its rows."""

    positions: Sequence[Position] = ()
    gics: Sequence[Gic] = ()
    cash: Money | None = None
    balances_in_text: bool | None = None  # the opening, closing and cash amounts were found


@dataclass(frozen=True, slots=True)
class Statement:
    rows: Sequence[Row]
    opening: Money | None = None
    closing: Money | None = None
    period_from: date | None = None
    period_to: date | None = None
    total_debits: Money | None = None  # as printed (a positive amount)
    total_credits: Money | None = None
    investments: Investments | None = None  # set for investment and GIC accounts


@dataclass(frozen=True, slots=True)
class Result:
    check: Check
    verdict: Verdict
    failing_rows: tuple[int, ...] = ()  # row indexes, for highlighting in the preview
    difference: Money | None = None  # what is missing for reconciliation or totals
    failing_positions: tuple[int, ...] = ()
    failing_gics: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class Report:
    results: tuple[Result, ...]

    @property
    def ok(self) -> bool:
        return all(r.verdict is not Verdict.FAIL for r in self.results)

    def verdict(self, check: Check) -> Verdict:
        return next(r.verdict for r in self.results if r.check is check)


def _sum(amounts: Sequence[Money], like: Money) -> Money:
    total = Money.zero(like.currency)
    for a in amounts:
        if a.currency != like.currency:
            raise CurrencyMismatchError("a statement mixes currencies")
        total += a
    return total


def _reconciliation(s: Statement) -> Result:
    if s.opening is None or s.closing is None:
        return Result(Check.RECONCILIATION, Verdict.NOT_APPLICABLE)
    expected = s.opening + _sum([r.amount for r in s.rows], s.opening)
    diff = s.closing - expected
    if diff.is_zero():
        return Result(Check.RECONCILIATION, Verdict.PASS)
    return Result(Check.RECONCILIATION, Verdict.FAIL, difference=diff)


def _running(s: Statement) -> Result:
    with_balance = [i for i, r in enumerate(s.rows) if r.balance_after is not None]
    if not with_balance:
        return Result(Check.RUNNING_BALANCE, Verdict.NOT_APPLICABLE)
    failing: list[int] = []
    previous = s.opening
    for i, r in enumerate(s.rows):
        if r.balance_after is None:
            # A row without a printed balance (several rows on one day) carries the sum forward.
            previous = previous + r.amount if previous is not None else None
            continue
        if previous is not None and previous + r.amount != r.balance_after:
            failing.append(i)
        previous = r.balance_after
    verdict = Verdict.FAIL if failing else Verdict.PASS
    return Result(Check.RUNNING_BALANCE, verdict, tuple(failing))


def _period(s: Statement, as_of: date) -> Result:
    start = s.period_from or date.min
    end = min(s.period_to or as_of, as_of)
    failing = tuple(i for i, r in enumerate(s.rows) if not start <= r.posted_on <= end)
    if not s.rows:
        return Result(Check.PERIOD, Verdict.NOT_APPLICABLE)
    return Result(Check.PERIOD, Verdict.FAIL if failing else Verdict.PASS, failing)


def _totals(s: Statement) -> Result:
    like = s.total_debits if s.total_debits is not None else s.total_credits
    if like is None:
        return Result(Check.TOTALS, Verdict.NOT_APPLICABLE)
    debits = -_sum([r.amount for r in s.rows if r.amount.is_negative()], like)
    credits = _sum([r.amount for r in s.rows if not r.amount.is_negative()], like)
    diff = Money.zero(like.currency)
    if s.total_debits is not None:
        diff += s.total_debits - debits
    if s.total_credits is not None:
        diff += s.total_credits - credits
    if diff.is_zero():
        return Result(Check.TOTALS, Verdict.PASS)
    return Result(Check.TOTALS, Verdict.FAIL, difference=diff)


def _missing(items: Sequence[Row] | Sequence[Position] | Sequence[Gic]) -> tuple[int, ...]:
    return tuple(i for i, x in enumerate(items) if x.in_text_layer is False)


def _text_layer(s: Statement) -> Result:
    inv = s.investments or Investments()
    flags = [x.in_text_layer for x in (*s.rows, *inv.positions, *inv.gics)]
    flags.append(inv.balances_in_text)
    if all(f is None for f in flags):
        return Result(Check.TEXT_LAYER, Verdict.NOT_APPLICABLE)
    return Result(
        Check.TEXT_LAYER,
        Verdict.FAIL if False in flags else Verdict.PASS,
        _missing(s.rows),
        failing_positions=_missing(inv.positions),
        failing_gics=_missing(inv.gics),
    )


def _positions_total(s: Statement, inv: Investments) -> Result:
    values = [p.value for p in inv.positions if p.value is not None]
    if s.closing is None or not values or len(values) < len(inv.positions):
        return Result(Check.POSITIONS_TOTAL, Verdict.NOT_APPLICABLE)
    found = _sum([*values, *([inv.cash] if inv.cash is not None else [])], s.closing)
    diff = s.closing - found
    if diff.is_zero():
        return Result(Check.POSITIONS_TOTAL, Verdict.PASS)
    return Result(Check.POSITIONS_TOTAL, Verdict.FAIL, difference=diff)


def _half_step(printed: Decimal) -> Decimal:
    """The most a printed number can differ from the unrounded one: half its last digit."""
    exponent = printed.as_tuple().exponent
    return Decimal(5).scaleb((exponent if isinstance(exponent, int) else 0) - 1)


def _price_agrees(units: Decimal, price: Decimal, value: Money) -> bool:
    with decimal.localcontext(CONTEXT):
        printed = value.to_decimal()
        # Fund prices are printed to 2-4 places but multiplied unrounded; units likewise.
        slack = (
            abs(units) * _half_step(price) + abs(price) * _half_step(units) + _half_step(printed)
        )
        return abs(units * price - printed) <= slack


def _unit_price(inv: Investments) -> Result:
    known = [
        (i, p.units, p.price, p.value)
        for i, p in enumerate(inv.positions)
        if p.units is not None and p.price is not None and p.value is not None
    ]
    if not known:
        return Result(Check.UNIT_PRICE, Verdict.NOT_APPLICABLE)
    failing = tuple(i for i, units, price, value in known if not _price_agrees(units, price, value))
    verdict = Verdict.FAIL if failing else Verdict.PASS
    return Result(Check.UNIT_PRICE, verdict, failing_positions=failing)


def _gic_dates(inv: Investments) -> Result:
    known = [
        (i, g.issued_on, g.matures_on)
        for i, g in enumerate(inv.gics)
        if g.issued_on is not None and g.matures_on is not None
    ]
    if not known:
        return Result(Check.GIC_DATES, Verdict.NOT_APPLICABLE)
    failing = tuple(i for i, issued, matures in known if matures <= issued)
    verdict = Verdict.FAIL if failing else Verdict.PASS
    return Result(Check.GIC_DATES, verdict, failing_gics=failing)


def _investment_results(s: Statement, inv: Investments, as_of: date) -> tuple[Result, ...]:
    return (
        Result(Check.RECONCILIATION, Verdict.NOT_APPLICABLE),
        Result(Check.RUNNING_BALANCE, Verdict.NOT_APPLICABLE),
        _period(s, as_of),
        Result(Check.TOTALS, Verdict.NOT_APPLICABLE),
        _text_layer(s),
        _positions_total(s, inv),
        _unit_price(inv),
        _gic_dates(inv),
    )


def check(statement: Statement, as_of: date) -> EngineResult[Report]:
    inv = statement.investments
    if inv is not None:
        report = Report(_investment_results(statement, inv, as_of))
    else:
        report = Report(
            (
                _reconciliation(statement),
                _running(statement),
                _period(statement, as_of),
                _totals(statement),
                _text_layer(statement),
            )
        )
    inputs = {
        "as_of": as_of,
        "opening": statement.opening,
        "closing": statement.closing,
        "from": statement.period_from,
        "to": statement.period_to,
        "debits": statement.total_debits,
        "credits": statement.total_credits,
        "rows": [[r.posted_on, r.amount, r.balance_after, r.in_text_layer] for r in statement.rows],
        "investments": inv,
    }
    return EngineResult[Report].of(report, engine_version=ENGINE_VERSION, inputs=inputs)


__all__ = [
    "ENGINE_VERSION",
    "Check",
    "Gic",
    "Investments",
    "Position",
    "Report",
    "Result",
    "Row",
    "Statement",
    "Verdict",
    "check",
]
