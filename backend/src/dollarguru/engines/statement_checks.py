"""Checks a parsed statement must pass before it is committed (M1.2 §3.3).

Pure. The same checks run on every parser's output, including Claude's reading of an unknown
PDF, so a number the model misread shows up as a failed check rather than a wrong balance
(CLAUDE.md non-negotiable 4: the LLM never decides a number on its own).

- **reconciliation:** opening balance + every row = closing balance, to the cent.
- **running_balance:** each row's printed balance = the previous balance + the row's amount.
- **period:** every row falls inside the stated period, and nothing is dated after `as_of`.
- **totals:** the statement's printed debit and credit totals equal the rows' sums.
- **text_layer:** (Claude extraction only) every amount also appears in the PDF's own text.

A check without the data it needs is `not_applicable`, never a pass.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from dollarguru.core.engine import EngineResult
from dollarguru.core.errors import CurrencyMismatchError
from dollarguru.core.money import Money

ENGINE_VERSION = "statement_checks/1"


class Check(StrEnum):
    RECONCILIATION = "reconciliation"
    RUNNING_BALANCE = "running_balance"
    PERIOD = "period"
    TOTALS = "totals"
    TEXT_LAYER = "text_layer"


class Verdict(StrEnum):
    PASS = "pass"  # noqa: S105 - not a password
    FAIL = "fail"
    NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True, slots=True)
class Row:
    posted_on: date
    amount: Money  # outflows negative
    balance_after: Money | None = None  # the statement's running balance, when printed
    in_text_layer: bool | None = None  # Claude extraction: the amount was found in the PDF text


@dataclass(frozen=True, slots=True)
class Statement:
    rows: Sequence[Row]
    opening: Money | None = None
    closing: Money | None = None
    period_from: date | None = None
    period_to: date | None = None
    total_debits: Money | None = None  # as printed (a positive amount)
    total_credits: Money | None = None


@dataclass(frozen=True, slots=True)
class Result:
    check: Check
    verdict: Verdict
    failing_rows: tuple[int, ...] = ()  # row indexes, for highlighting in the preview
    difference: Money | None = None  # what is missing for reconciliation or totals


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
    if s.total_debits is None and s.total_credits is None:
        return Result(Check.TOTALS, Verdict.NOT_APPLICABLE)
    like = s.total_debits or s.total_credits
    assert like is not None  # noqa: S101 - narrowed by the check above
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


def _text_layer(s: Statement) -> Result:
    known = [i for i, r in enumerate(s.rows) if r.in_text_layer is not None]
    if not known:
        return Result(Check.TEXT_LAYER, Verdict.NOT_APPLICABLE)
    failing = tuple(i for i in known if s.rows[i].in_text_layer is False)
    return Result(Check.TEXT_LAYER, Verdict.FAIL if failing else Verdict.PASS, failing)


def check(statement: Statement, as_of: date) -> EngineResult[Report]:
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
    }
    return EngineResult[Report].of(report, engine_version=ENGINE_VERSION, inputs=inputs)


__all__ = [
    "ENGINE_VERSION",
    "Check",
    "Report",
    "Result",
    "Row",
    "Statement",
    "Verdict",
    "check",
]
