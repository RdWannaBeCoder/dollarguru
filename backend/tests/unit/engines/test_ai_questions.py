"""What may be asked of Claude, and how its answer and dated rules enter the decision
(docs/specs/M1.8.md §3.4, §3.5). Made-up shop names only."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from dollarguru.contexts.ledger.application.wording import packaged_patterns
from dollarguru.contexts.platform.application.refdata import read_files
from dollarguru.core.currency import CAD
from dollarguru.core.money import Money
from dollarguru.engines.ai_questions import Question, private_words, question
from dollarguru.engines.categorize import PatternIndex, RowFacts, Step, decide, read_signals
from dollarguru.engines.merchant_names import MerchantIndex, SystemMerchant
from dollarguru.engines.rules import RuleTarget, first_match, parse_rule

BUNDLE, _ = read_files()
GROUPS = {c.key: str(c.grp) for c in BUNDLE.categories}
MERCHANTS = MerchantIndex(
    [
        SystemMerchant("known", "Known Shop", ("KNOWN SHOP",), "groceries"),
        SystemMerchant("mixed", "Mixed Shop", ("MIXED SHOP",), None),
    ]
)
PATTERNS = PatternIndex(packaged_patterns())
PRIVATE = private_words(["Alex J. Rivera", "Sam Rivera"])
ACCOUNT = UUID(int=1)


def row(desc: str, amount: int = -1000, **kw: Any) -> RowFacts:
    return RowFacts(ACCOUNT, "credit_card", Money(amount, CAD), date(2026, 11, 10), (desc,), **kw)


def ask(facts: RowFacts) -> Question | None:
    return question(facts, read_signals(facts, PATTERNS, MERCHANTS, GROUPS), PRIVATE)


def test_only_the_cleaned_description_direction_and_account_kind() -> None:
    assert ask(row("ZZQ KIOSK")) == Question("ZZQ KIOSK", "out", "credit_card")
    assert ask(row("ZZQ KIOSK", 500)) == Question("ZZQ KIOSK", "in", "credit_card")
    assert ask(row("MIXED SHOP")) == Question("MIXED SHOP", "out", "credit_card")


def test_private_words_skip_initials() -> None:
    assert private_words(["Alex J. Rivera"]) == {"ALEX", "RIVERA"}


@pytest.mark.parametrize(
    "facts",
    [
        row("E-TRANSFER TO ZZQ KIOSK"),
        row("CHEQUE 118"),
        row("KNOWN SHOP"),
        row("***"),
        row("QX 1"),
        row("RIVERA PLUMBING"),
        row("ZZQ KIOSK", provider_merchant="Sam's Kiosk Rivera"),
        row("ZZQ KIOSK", provider_category="TRANSFER_OUT_ACCOUNT", provider_confidence="LOW"),
        row("ZZQ KIOSK", 900, provider_category="INCOME_WAGES", provider_confidence="LOW"),
        row("ZZQ", provider_category="TRAVEL_FLIGHTS", provider_confidence="HIGH"),
    ],
)
def test_never_asked(facts: RowFacts) -> None:
    assert ask(facts) is None


@given(st.text(max_size=80), st.integers(-10_000, 10_000))
def test_nothing_private_ever_leaves(text: str, amount: int) -> None:
    asked = ask(row(f"{text} SHOP 4511 88123456", amount or 1))
    if asked is not None:
        tokens = asked.descriptor.split()
        assert not set(tokens) & PRIVATE
        assert all(sum(c.isdigit() for c in t) < 4 for t in tokens)
        assert len(asked.descriptor) <= 60


def test_claudes_answer_is_only_used_when_nothing_else_fits_and_goes_to_review() -> None:
    def run(facts: RowFacts, suggestion: str) -> Any:
        signals = read_signals(facts, PATTERNS, MERCHANTS, GROUPS)
        return decide(facts, signals, [], GROUPS, suggestion=suggestion).value

    d = run(row("ZZQ KIOSK"), "dining")
    assert (d.category, d.step, d.needs_review) == ("dining", Step.CLAUDE, True)
    assert run(row("KNOWN SHOP"), "dining").step is Step.MERCHANT
    # Claude can't call money out income.
    assert run(row("ZZQ KIOSK"), "salary").category == "uncategorized"


def test_a_rule_without_the_past_only_takes_rows_that_arrived_since() -> None:
    since = datetime(2026, 12, 1, tzinfo=UTC)
    rule = parse_rule(UUID(int=7), {"direction": "out"}, {"exclude": True}, since)

    def hit(arrived: datetime | None) -> bool:
        target = RuleTarget(None, (), Money(-1, CAD), ACCOUNT, None, arrived)
        return first_match([rule], target) is not None

    assert hit(since)
    assert not hit(since - timedelta(seconds=1))
    assert not hit(None)
