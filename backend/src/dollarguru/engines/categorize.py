"""Decide one transaction's category: first match wins (FR-020; docs/specs/M1.8.md §3.1).

Pure. The order is

    0  a person's edit            never reaches this module: the caller skips the row
    1  a linked transfer          `Link`, from engines/transfers.py
    2  the household's rules      engines/rules.py
    3  the bank's own wording     refdata/descriptor_patterns.yaml
    4  a known merchant's default refdata/merchants.yaml
    5  the provider's category    only when the provider is confident; shown as an estimate
    6  Claude's suggestion        only when switched on; counted, and in Review until confirmed
    7  nothing                    `uncategorized`, in Review

`read_signals` runs first, because what the wording says also decides which rows can be one side
of a transfer. Every decision names its step and reason, so "Why this category?" has an answer.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from dollarguru.core.engine import EngineResult
from dollarguru.core.money import Money
from dollarguru.engines import investment_flows, plaid_mapping
from dollarguru.engines.merchant_names import MerchantIndex, MerchantMatch, identify, words
from dollarguru.engines.rules import Rule, RuleTarget, first_match
from dollarguru.engines.transfers import DEBT_KINDS, INVESTMENT_KINDS, Evidence

ENGINE_VERSION = "categorize/3"
UNCATEGORIZED = "uncategorized"
TRANSFER = "transfer"
NO_MATCH = "no_match"  # the reason of a row nothing recognized

# Categories that can be one side of a transfer between two of the household's own accounts.
# Cash and tax leave the household's accounts, although they sit in the `transfer` group.
PAIRABLE = frozenset(
    {
        TRANSFER,
        "credit_card_payment",
        "mortgage_principal",
        "loan_principal",
        "savings_tfsa",
        "savings_rrsp",
        "savings_fhsa",
        "savings_resp",
        "savings_non_registered",
        "savings_emergency",
    }
)


class Step(StrEnum):
    """What decided a category (`txn_annotation.step`)."""

    PERSON = "person"
    TRANSFER = "transfer"
    RULE = "rule"
    WORDING = "wording"
    MERCHANT = "merchant"
    PROVIDER = "provider"
    CLAUDE = "claude"
    NONE = "none"


@dataclass(frozen=True, slots=True)
class Pattern:
    key: str
    phrases: tuple[str, ...]  # in `words` form
    category: str | None
    evidence: Evidence
    direction: str | None = None  # in | out
    accounts: frozenset[str] = frozenset()  # account kinds; empty: any
    names_merchant: bool = False
    first: bool = False  # tried before the others, whatever its length


@dataclass(frozen=True, slots=True)
class RowFacts:
    account_id: UUID
    account_kind: str
    amount: Money
    day: date | None
    wordings: tuple[str, ...]  # the bank's descriptions, best first
    provider_merchant: str | None = None
    provider_category: str | None = None  # the provider's own code
    provider_confidence: str | None = None
    arrived_at: datetime | None = None  # when the household first had the row


@dataclass(frozen=True, slots=True)
class Signals:
    merchant: MerchantMatch | None
    pattern: Pattern | None
    provider_category: str | None  # our key, when the provider is confident
    evidence: Evidence


@dataclass(frozen=True, slots=True)
class Link:
    """The row's place in a linked transfer."""

    category: str  # from transfers.out_category, or `transfer` for the incoming side


@dataclass(frozen=True, slots=True)
class Decision:
    category: str  # a system key, or a household category's id
    kind: str  # a txn_kind value
    step: Step
    reason: str
    needs_review: bool = False
    tags: tuple[str, ...] = ()
    excluded: bool = False
    business: bool = False
    rule_id: UUID | None = None


class PatternIndex:
    """Bank wording patterns: the longest whole-word phrase wins, then the earlier entry."""

    def __init__(self, patterns: Iterable[Pattern]) -> None:
        phrases = [(phrase, n, p) for n, p in enumerate(patterns) for phrase in p.phrases]
        self._phrases = [
            (f" {phrase} ", p)
            for phrase, _, p in sorted(
                phrases, key=lambda x: (not x[2].first, -len(x[0]), x[1], x[0])
            )
        ]

    def find(self, wordings: Sequence[str], direction: str, account_kind: str) -> Pattern | None:
        for text in wordings:
            padded = f" {words(text)} "
            for phrase, p in self._phrases:
                if (
                    phrase in padded
                    and p.direction in {None, direction}
                    and (not p.accounts or account_kind in p.accounts)
                ):
                    return p
        return None


def fits(category: str, amount: Money, groups: Mapping[str, str]) -> bool:
    """A default can't call money out income, or money in a debt payment or a contribution."""
    group = groups[category]
    if group == "income":
        return amount.is_positive()
    if group in {"debt", "savings"}:
        return amount.is_negative()
    return True


def _evidence(
    pattern: Pattern | None,
    merchant: MerchantMatch | None,
    provider: str | None,
    facts: RowFacts,
) -> Evidence:
    if pattern is not None and pattern.evidence is not Evidence.NONE:
        return pattern.evidence
    if merchant is not None and merchant.system is not None and merchant.system.category:
        known = merchant.system.category in PAIRABLE
        return Evidence.STRONG if known else Evidence.AGAINST
    if provider is not None:
        return Evidence.STRONG if provider in PAIRABLE else Evidence.AGAINST
    # Money into a card or loan is usually a payment, but money out of one is a purchase.
    if facts.account_kind in INVESTMENT_KINDS or (
        facts.account_kind in DEBT_KINDS and facts.amount.is_positive()
    ):
        return Evidence.ACCOUNT
    return Evidence.NONE


def read_signals(
    facts: RowFacts,
    patterns: PatternIndex,
    merchants: MerchantIndex,
    groups: Mapping[str, str],
) -> Signals:
    """What the row's own words say. `groups` maps every usable category to its group."""
    if facts.provider_category in investment_flows.ALL_CODES:
        # The activity itself says what this is. Its wording would mislead: "TFSA WITHDRAWAL" on
        # the TFSA is not a contribution, and a grant must never pair (M1.4 §3.2, §3.4).
        grant = facts.provider_category == investment_flows.GRANT_CODE
        evidence = Evidence.AGAINST if grant else Evidence.STRONG
        return Signals(None, None, TRANSFER, evidence)
    direction = "out" if facts.amount.is_negative() else "in"
    pattern = patterns.find(facts.wordings, direction, facts.account_kind)
    # "E-TRANSFER FROM S. RIVERA" or "SERVICE CHARGE" names no merchant, and a person's name
    # must not become one.
    merchant = (
        identify(merchants, facts.provider_merchant, facts.wordings)
        if pattern is None or pattern.names_merchant
        else None
    )
    provider = plaid_mapping.map_category(facts.provider_category, facts.provider_confidence)
    if provider is not None and not fits(provider, facts.amount, groups):
        provider = None
    return Signals(merchant, pattern, provider, _evidence(pattern, merchant, provider, facts))


_KIND_BY_CATEGORY: Mapping[str, str] = {
    "bank_fees": "fee",
    "interest_income": "interest",
    "dividend_income": "dividend",
    "loan_interest": "debt_interest",
    "mortgage_interest": "debt_interest",
    "mortgage_principal": "debt_principal",
    "loan_principal": "debt_principal",
    "tax_instalment": "tax_payment",
    "tax_payment": "tax_payment",
}
_KIND_BY_GROUP: Mapping[str, str] = {
    "income": "income",
    "savings": "investment_contribution",
    "debt": "debt_principal",
    "transfer": "transfer",
}


def kind_for(category: str, group: str, amount: Money) -> str:
    """`txn.kind` from the category, so reports have one definition of each kind (FR-032).

    Money back in a spending category is a `refund`: it lowers that category's spending instead
    of looking like income. Unsorted money in stays `income` until someone says what it was.
    """
    if group in _KIND_BY_GROUP or not amount.is_positive():
        return _KIND_BY_CATEGORY.get(category) or _KIND_BY_GROUP.get(group, "spend")
    return "income" if category == UNCATEGORIZED else "refund"


@dataclass(frozen=True, slots=True)
class _Choice:
    category: str
    step: Step
    reason: str
    needs_review: bool = False


def _after_rules(
    facts: RowFacts, signals: Signals, groups: Mapping[str, str], suggestion: str | None
) -> _Choice:
    pattern, merchant = signals.pattern, signals.merchant
    if pattern is not None:
        reason = f"wording:{pattern.key}"
        if pattern.category is None:
            return _Choice(UNCATEGORIZED, Step.NONE, reason, needs_review=True)
        return _Choice(pattern.category, Step.WORDING, reason)
    default = merchant.system.category if merchant and merchant.system else None
    if merchant is not None and default is not None and fits(default, facts.amount, groups):
        return _Choice(default, Step.MERCHANT, f"merchant:{merchant.key}")
    if signals.provider_category is not None:
        return _Choice(
            signals.provider_category, Step.PROVIDER, f"provider:{facts.provider_category}"
        )
    if suggestion is not None and fits(suggestion, facts.amount, groups):
        return _Choice(suggestion, Step.CLAUDE, "claude", needs_review=True)
    return _Choice(UNCATEGORIZED, Step.NONE, NO_MATCH, needs_review=True)


def decide(
    facts: RowFacts,
    signals: Signals,
    rules: Sequence[Rule],
    groups: Mapping[str, str],
    *,
    link: Link | None = None,
    ambiguous: bool = False,
    suggestion: str | None = None,
) -> EngineResult[Decision]:
    """The category of one row.

    `suggestion`: Claude's cached answer for the row's description, a system category key.
    `ambiguous`: the row could be one side of several transfers, so it also goes to Review.
    A rule that only tags, excludes or marks business leaves the category to the later steps.
    """
    rule: Rule | None = None
    if link is not None:
        choice = _Choice(link.category, Step.TRANSFER, "transfer:linked")
    else:
        merchant_key = signals.merchant.key if signals.merchant else None
        wordings = tuple(words(w) for w in facts.wordings)
        rule = first_match(
            rules,
            RuleTarget(
                merchant_key,
                wordings,
                facts.amount,
                facts.account_id,
                facts.day,
                facts.arrived_at,
            ),
        )
        chosen = None
        if rule is not None:
            chosen = TRANSFER if rule.actions.transfer else rule.actions.category
        if rule is not None and chosen is not None:
            choice = _Choice(chosen, Step.RULE, f"rule:{rule.rule_id}", needs_review=ambiguous)
        else:
            choice = _after_rules(facts, signals, groups, suggestion)
    actions = rule.actions if rule is not None else None
    decision = Decision(
        category=choice.category,
        kind=kind_for(choice.category, groups[choice.category], facts.amount),
        step=choice.step,
        reason=choice.reason,
        needs_review=choice.needs_review or ambiguous,
        tags=actions.tags if actions else (),
        excluded=actions.exclude if actions else False,
        business=actions.business if actions else False,
        rule_id=rule.rule_id if rule is not None else None,
    )
    return EngineResult[Decision].of(
        decision,
        engine_version=ENGINE_VERSION,
        inputs={
            "facts": facts,
            "signals": signals,
            "rule": rule,
            "link": link,
            "ambiguous": ambiguous,
            "suggestion": suggestion,
        },
    )
