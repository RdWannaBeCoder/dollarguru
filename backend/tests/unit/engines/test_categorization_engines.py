"""Merchant names, transfer pairing, rules and the category decision (docs/specs/M1.8.md §3)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest

from dollarguru.contexts.ledger.application.wording import packaged_patterns, parse_patterns
from dollarguru.contexts.platform.application.refdata import read_files
from dollarguru.core.currency import CAD, USD
from dollarguru.core.money import Money
from dollarguru.engines import plaid_mapping
from dollarguru.engines.categorize import (
    Link,
    PatternIndex,
    RowFacts,
    Step,
    decide,
    kind_for,
    read_signals,
)
from dollarguru.engines.merchant_names import (
    MerchantIndex,
    SystemMerchant,
    clean_descriptor,
    fold,
    identify,
    words,
)
from dollarguru.engines.rules import RuleError, RuleTarget, first_match, matches, parse_rule
from dollarguru.engines.transfers import (
    AccountFacts,
    Evidence,
    Leg,
    Pair,
    out_category,
    pair,
)

BUNDLE, _ = read_files()
GROUPS = {c.key: str(c.grp) for c in BUNDLE.categories}
MERCHANTS = MerchantIndex(
    SystemMerchant(m.key, m.name, m.aliases, m.category) for m in BUNDLE.merchants
)
PATTERNS = PatternIndex(packaged_patterns())
CHQ, CARD, TFSA, HISA = (UUID(int=n) for n in range(1, 5))


def uid(n: int) -> UUID:
    return UUID(int=n)


# ------------------------------------------------------------------------- merchant names


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("POS PURCHASE GLEBE PIZZA #1234 OTTAWA ON", "GLEBE PIZZA"),
        ("SQ *Rideau Café", "RIDEAU CAFE"),
        ("LAKEVIEW GROCER #112 OTTAWA", "LAKEVIEW GROCER"),
        ("CITY OF OTTAWA", "CITY OF OTTAWA"),
        ("RIVERSIDE MKT TORONTO ON CA", "RIVERSIDE MKT"),
        ("ROGERS PAP", "ROGERS"),
        ("7 ELEVEN 3312", "7 ELEVEN"),
        ("99812 33", ""),
        ("***", ""),
        ("ON", "ON"),
    ],
)
def test_clean_descriptor(text: str, expected: str) -> None:
    assert clean_descriptor(text) == expected


def test_fold_and_words() -> None:
    assert fold(" Vidéotron  inc ") == "VIDEOTRON INC"
    assert words("TFR-TO C/C") == "TFR TO C C"


def test_identify_gives_one_key_for_every_route() -> None:
    plaid = identify(MERCHANTS, "Tim Hortons", ["TIM HORTONS #12"])
    csv = identify(MERCHANTS, None, ["POS PURCHASE TIM HORTONS #1234 OTTAWA ON"])
    assert plaid is not None
    assert csv is not None
    assert plaid.key == csv.key == "sys:tim_hortons"
    provider = identify(MERCHANTS, "Glebe  Pizza", ["whatever"])
    bank = identify(MERCHANTS, None, ["", "GLEBE PIZZA #3"])
    assert provider is not None
    assert bank is not None
    assert provider.key == bank.key == "name:glebe pizza"
    assert (provider.name, bank.name) == ("Glebe Pizza", "Glebe Pizza")
    assert identify(MERCHANTS, "#", ["123456"]) is None


def test_aliases_match_whole_starts_and_prefer_the_longest() -> None:
    index = MerchantIndex(
        [
            SystemMerchant("costco", "Costco", ("COSTCO",), "groceries"),
            SystemMerchant("costco_gas", "Costco Gas", ("COSTCO GAS",), "fuel"),
            SystemMerchant("esso", "Esso", ("ESSO",), "fuel"),
        ]
    )

    def key(text: str) -> str | None:
        found = index.find(text)
        return found.key if found else None

    assert key("COSTCO GAS W123") == "costco_gas"
    assert key("COSTCOWHOLESALE") == "costco"
    assert key("ESSO 1234") == key("CIRCLE K/ESSO") == "esso"
    assert key("ESSONNE SPA") is None
    assert key("ACCESSO") is None
    assert key("ESSONNE ESSO") == "esso"


# ------------------------------------------------------------------------------ transfers


def leg(
    n: int,
    account: UUID,
    amount: int,
    day: int = 10,
    evidence: Evidence = Evidence.STRONG,
    currency: Any = CAD,
) -> Leg:
    return Leg(uid(n), account, Money(amount, currency), date(2026, 11, day), evidence)


def linked(*legs: Leg, blocked: frozenset[Pair] = frozenset()) -> set[tuple[int, int]]:
    return {(p.out_id.int, p.in_id.int) for p, _ in pair(legs, blocked).value.linked}


def suggested(*legs: Leg) -> set[tuple[int, int]]:
    return {(p.out_id.int, p.in_id.int) for p, _ in pair(legs).value.suggested}


def test_one_pair_links_within_five_days() -> None:
    assert linked(leg(11, CHQ, -500, 10), leg(12, HISA, 500, 15)) == {(11, 12)}
    assert linked(leg(11, CHQ, -500, 10), leg(12, HISA, 500, 16)) == set()


@pytest.mark.parametrize(
    ("a", "b", "links"),
    [
        (Evidence.STRONG, Evidence.NONE, True),
        (Evidence.NONE, Evidence.ACCOUNT, True),
        (Evidence.ETRANSFER, Evidence.ETRANSFER, True),
        (Evidence.ETRANSFER, Evidence.STRONG, True),
        (Evidence.ETRANSFER, Evidence.ACCOUNT, False),
        (Evidence.NONE, Evidence.NONE, False),
        (Evidence.STRONG, Evidence.AGAINST, False),
    ],
)
def test_evidence(a: Evidence, b: Evidence, links: bool) -> None:
    rows = leg(11, CHQ, -500, evidence=a), leg(12, HISA, 500, evidence=b)
    assert bool(linked(*rows)) is links
    assert suggested(*rows) == set()


def test_never_the_same_account_currency_or_a_rejected_pair() -> None:
    assert linked(leg(11, CHQ, -500), leg(12, CHQ, 500)) == set()
    assert linked(leg(11, CHQ, -500), leg(12, HISA, 500, currency=USD)) == set()
    assert linked(leg(11, CHQ, 0), leg(12, HISA, 0)) == set()
    rejected = frozenset({Pair(uid(11), uid(12))})
    assert linked(leg(11, CHQ, -500), leg(12, HISA, 500), blocked=rejected) == set()


def test_equal_rows_between_two_accounts_link_by_closest_dates() -> None:
    rows = [
        leg(11, CHQ, -500, 10),
        leg(12, CHQ, -500, 12),
        leg(21, HISA, 500, 11),
        leg(22, HISA, 500, 12),
        leg(23, HISA, 500, 14),
    ]
    assert linked(*rows) == linked(*reversed(rows)) == {(11, 21), (12, 22)}
    # Every row has a partner, but the first and the last are too far apart to be one.
    assert linked(
        leg(11, CHQ, -500, 3),
        leg(12, CHQ, -500, 10),
        leg(21, HISA, 500, 6),
        leg(22, HISA, 500, 14),
        leg(23, HISA, 500, 15),
    ) == {(11, 21), (12, 22)}
    # More rows out than in: the far one stays unlinked.
    assert linked(leg(11, CHQ, -500, 6), leg(12, CHQ, -500, 10), leg(21, HISA, 500, 10)) == {
        (12, 21)
    }
    assert linked(leg(11, CHQ, -500, 6), leg(12, CHQ, -500, 10), leg(21, HISA, 500, 6)) == {
        (11, 21)
    }


def test_partners_in_different_accounts_are_only_suggested() -> None:
    rows = [leg(11, CHQ, -500), leg(21, HISA, 500), leg(22, TFSA, 500, 11)]
    assert linked(*rows) == set()
    assert suggested(*rows) == {(11, 21), (11, 22)}
    many = [leg(11, CHQ, -500), *(leg(20 + n, uid(50 + n), 500, 10 + n) for n in range(5))]
    assert suggested(*many) == {(11, 20), (11, 21), (11, 22)}


def test_scores_and_envelope() -> None:
    result = pair([leg(11, CHQ, -500), leg(12, HISA, 500, 12, Evidence.NONE)])
    assert result.value.linked[0][1] == Decimal("0.930")
    assert result.engine_version == "transfers/2"
    with pytest.raises(ValueError, match="twice"):
        pair([leg(11, CHQ, -500), leg(11, HISA, 500)])


@pytest.mark.parametrize(
    ("source", "target", "expected"),
    [
        (("depository", None), ("credit_card", None), "credit_card_payment"),
        (("depository", None), ("mortgage", None), "mortgage_principal"),
        (("depository", None), ("line_of_credit", None), "loan_principal"),
        (("depository", None), ("investment", "TFSA"), "savings_tfsa"),
        (("investment", None), ("investment", "RRSP"), "savings_rrsp"),
        (("depository", None), ("investment", "RRIF"), "transfer"),
        (("depository", None), ("investment", None), "savings_non_registered"),
        (("investment", None), ("investment", None), "transfer"),
        (("investment", "TFSA"), ("investment", "TFSA"), "transfer"),
        (("investment", "TFSA"), ("depository", None), "transfer"),
    ],
)
def test_out_category(
    source: tuple[str, str | None], target: tuple[str, str | None], expected: str
) -> None:
    assert out_category(AccountFacts(*source), AccountFacts(*target)) == expected
    assert expected in GROUPS


# ---------------------------------------------------------------------------------- rules


def target(**kw: Any) -> RuleTarget:
    base: dict[str, Any] = {
        "merchant_key": "sys:tim_hortons",
        "wordings": ("TIM HORTONS 1234",),
        "amount": Money(-450, CAD),
        "account_id": CHQ,
        "day": date(2026, 11, 30),
    }
    return RuleTarget(**{**base, **kw})


ACT = {"set_category": "coffee"}


@pytest.mark.parametrize(
    ("conditions", "hit"),
    [
        ({"merchant": "sys:tim_hortons"}, True),
        ({"merchant": "sys:starbucks"}, False),
        ({"description": {"op": "contains", "value": "hortons"}}, True),
        ({"description": {"op": "starts_with", "value": "Tim"}}, True),
        ({"description": {"op": "starts_with", "value": "hortons"}}, False),
        ({"description": {"op": "equals", "value": "tim-hortons #1234"}}, True),
        ({"description": {"op": "equals", "value": "tim"}}, False),
        ({"direction": "out"}, True),
        ({"direction": "in"}, False),
        ({"amount": {"min": "4.50"}}, True),
        ({"amount": {"max": "4.49"}}, False),
        ({"amount": {"min": "4.51", "max": "9.00"}}, False),
        ({"accounts": [str(CHQ)]}, True),
        ({"accounts": [str(CARD)]}, False),
        ({"day_of_month": {"from": 28, "to": 3}}, True),
        ({"day_of_month": {"from": 1, "to": 29}}, False),
        ({"merchant": "sys:tim_hortons", "direction": "in"}, False),
    ],
)
def test_rule_conditions(conditions: dict[str, Any], hit: bool) -> None:
    assert matches(parse_rule(uid(1), conditions, ACT).conditions, target()) is hit


def test_rule_day_needs_a_date_and_first_match_wins() -> None:
    month_end = parse_rule(uid(1), {"day_of_month": {"from": 28, "to": 31}}, ACT)
    any_out = parse_rule(uid(2), {"direction": "out"}, {"add_tags": ["b", "a", "a"]})
    assert first_match([month_end, any_out], target()) == month_end
    assert first_match([month_end, any_out], target(day=None)) == any_out
    assert any_out.actions.tags == ("a", "b")
    assert first_match([], target()) is None


@pytest.mark.parametrize(
    ("conditions", "actions", "message"),
    [
        ([], ACT, "must be an object"),
        ({}, ACT, "at least one condition"),
        ({"regex": ".*"}, ACT, "unknown condition: regex"),
        ({"merchant": " "}, ACT, "must be text"),
        ({"direction": "up"}, ACT, "one of in, out"),
        ({"description": {"op": "contains", "value": "##"}}, ACT, "letter or a digit"),
        ({"amount": {}}, ACT, "a min or a max"),
        ({"amount": {"min": "x"}}, ACT, "decimal string"),
        ({"amount": {"min": "-1"}}, ACT, "zero or more"),
        ({"amount": {"min": "NaN"}}, ACT, "zero or more"),
        ({"amount": {"min": "2", "max": "1"}}, ACT, "min is above max"),
        ({"day_of_month": {"from": 0, "to": 3}}, ACT, "day from 1 to 31"),
        ({"accounts": []}, ACT, "at least one entry"),
        ({"accounts": [1]}, ACT, "must be text"),
        ({"accounts": ["nope"]}, ACT, "account ids"),
        ({"direction": "in"}, {}, "at least one action"),
        ({"direction": "in"}, {"exclude": "yes"}, "true or false"),
        ({"direction": "in"}, {"transfer": True, "set_category": "rent"}, "not both"),
    ],
)
def test_bad_rules_are_refused(conditions: Any, actions: Any, message: str) -> None:
    with pytest.raises(RuleError, match=message):
        parse_rule(uid(1), conditions, actions)


# ------------------------------------------------------------------------------- decisions


def row(desc: str, amount: int = -1000, kind: str = "depository", **kw: Any) -> RowFacts:
    return RowFacts(CHQ, kind, Money(amount, CAD), date(2026, 11, 10), (desc,), **kw)


def signals(facts: RowFacts) -> Any:
    return read_signals(facts, PATTERNS, MERCHANTS, GROUPS)


def run(facts: RowFacts, rules: Any = (), **kw: Any) -> Any:
    return decide(facts, signals(facts), rules, GROUPS, **kw).value


@pytest.mark.parametrize(
    ("facts", "category", "step", "kind", "review"),
    [
        (row("CRA INSTALMENT SAM"), "tax_instalment", "wording", "tax_payment", False),
        (row("CANADA CHILD BENEFIT", 18650), "benefits", "wording", "income", False),
        (row("LOC INTEREST"), "loan_interest", "wording", "debt_interest", False),
        (row("INTEREST CREDIT", 12), "interest_income", "wording", "interest", False),
        (row("Service Charge"), "bank_fees", "wording", "fee", False),
        (row("CEDAR MTG PMT 3001"), "mortgage_principal", "wording", "debt_principal", False),
        (row("MB-TRANSFER TO 5512"), "transfer", "wording", "transfer", False),
        (
            row("TANGERINE RSP CONTRIBUTION"),
            "savings_rrsp",
            "wording",
            "investment_contribution",
            False,
        ),
        (
            row("TRANSFER TO SUMMIT TFSA"),
            "savings_tfsa",
            "wording",
            "investment_contribution",
            False,
        ),
        (row("INTERAC E-TRANSFER FEE"), "bank_fees", "wording", "fee", False),
        (row("E-TRANSFER RENT 1204", 265000), "uncategorized", "none", "income", True),
        (row("CHEQUE 118"), "uncategorized", "none", "spend", True),
        (row("PAYMENT", 5000, "credit_card"), "transfer", "wording", "transfer", False),
        (row("PAYMENT", 5000), "uncategorized", "none", "income", True),
        (row("TIM HORTONS #1"), "coffee", "merchant", "spend", False),
        (row("LOBLAWS 1042", 1000), "groceries", "merchant", "refund", False),
        (row("DRAFT HOUSE PUB"), "uncategorized", "none", "spend", True),
        (
            row(
                "RIDEAU CAFE",
                provider_category="FOOD_AND_DRINK_COFFEE",
                provider_confidence="HIGH",
            ),
            "coffee",
            "provider",
            "spend",
            False,
        ),
        (
            row(
                "RIDEAU CAFE",
                provider_category="FOOD_AND_DRINK_COFFEE",
                provider_confidence="MEDIUM",
            ),
            "uncategorized",
            "none",
            "spend",
            True,
        ),
        # The provider can't call money out income.
        (
            row("ACME", provider_category="INCOME_SALARY", provider_confidence="VERY_HIGH"),
            "uncategorized",
            "none",
            "spend",
            True,
        ),
    ],
)
def test_pipeline_steps(facts: RowFacts, category: str, step: str, kind: str, review: bool) -> None:
    d = run(facts)
    assert (d.category, d.step.value, d.kind, d.needs_review) == (category, step, kind, review)


def test_link_beats_rules_and_rules_beat_wording() -> None:
    rule = parse_rule(uid(7), {"direction": "out"}, {"set_category": "gifts", "business": True})
    facts = row("SERVICE CHARGE")
    d = run(facts, [rule])
    assert (d.category, d.step, d.reason, d.business) == (
        "gifts",
        Step.RULE,
        f"rule:{uid(7)}",
        True,
    )
    linked_row = run(facts, [rule], link=Link("credit_card_payment"))
    assert (linked_row.category, linked_row.step, linked_row.rule_id) == (
        "credit_card_payment",
        Step.TRANSFER,
        None,
    )


def test_rule_that_only_tags_leaves_the_category_alone() -> None:
    rule = parse_rule(uid(7), {"direction": "out"}, {"add_tags": ["work"], "exclude": True})
    d = run(row("TIM HORTONS"), [rule])
    assert (d.category, d.step, d.tags, d.excluded, d.rule_id) == (
        "coffee",
        Step.MERCHANT,
        ("work",),
        True,
        uid(7),
    )


def test_rule_marks_a_transfer_and_ambiguous_rows_go_to_review() -> None:
    rule = parse_rule(uid(7), {"direction": "out"}, {"transfer": True})
    assert run(row("TIM HORTONS"), [rule]).category == "transfer"
    d = run(row("TRANSFER TO 123"), ambiguous=True)
    assert (d.category, d.needs_review) == ("transfer", True)


def test_a_persons_name_never_becomes_a_merchant() -> None:
    assert signals(row("E-TRANSFER FROM S. RIVERA", 60000)).merchant is None
    assert signals(row("CEDAR MTG PMT 3001")).merchant.key == "name:cedar mtg pmt"


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        (row("E-TRANSFER TO A"), Evidence.ETRANSFER),
        (row("TRANSFER TO 1"), Evidence.STRONG),
        (row("LOBLAWS"), Evidence.AGAINST),
        (row("ACME", 100, "credit_card"), Evidence.ACCOUNT),
        (row("ACME", -100, "credit_card"), Evidence.NONE),
        (row("ACME", -100, "investment"), Evidence.ACCOUNT),
        (row("TFSA WITHDRAWAL", -100, "investment"), Evidence.STRONG),
        # Buying a fund inside the account is not another contribution (M1.4 §2, item 3).
        (row("MUTUAL FUND PURCHASE", -100, "investment"), Evidence.AGAINST),
        (row("TFSA MUTUAL FUND PURCHASE", -100, "investment"), Evidence.AGAINST),
        (row("MUTUAL FUND PURCHASE", -100), Evidence.STRONG),
        (row("ACME"), Evidence.NONE),
        (
            row("X1", provider_category="TRANSFER_OUT_SAVINGS", provider_confidence="HIGH"),
            Evidence.STRONG,
        ),
        (
            row("X1", provider_category="TRAVEL_FLIGHTS", provider_confidence="HIGH"),
            Evidence.AGAINST,
        ),
    ],
)
def test_evidence_from_wording(facts: RowFacts, expected: Evidence) -> None:
    assert signals(facts).evidence is expected


def test_a_merchant_default_that_is_a_transfer_is_evidence() -> None:
    lender = MerchantIndex([SystemMerchant("lender", "Lender", ("LENDERCO",), "loan_principal")])
    out, back = row("LENDERCO"), row("LENDERCO", 1000)
    assert read_signals(out, PATTERNS, lender, GROUPS).evidence is Evidence.STRONG
    # A debt category can't describe money in, so the row falls through to Review.
    s = read_signals(back, PATTERNS, lender, GROUPS)
    assert decide(back, s, [], GROUPS).value.category == "uncategorized"


def test_kinds() -> None:
    def kind(category: str, amount: int) -> str:
        return kind_for(category, GROUPS[category], Money(amount, CAD))

    assert kind("salary", 1) == "income"
    assert kind("bank_fees", 1) == "refund"
    assert kind("bank_fees", -1) == "fee"
    assert kind("mortgage_interest", -1) == "debt_interest"
    assert kind("cash_withdrawal", -1) == "transfer"
    assert kind("business_expense", -1) == "spend"


# ---------------------------------------------------------------------------- shipped data


def test_every_shipped_category_exists() -> None:
    used = {p.category for p in packaged_patterns() if p.category}
    used |= {c for c in plaid_mapping.CATEGORY_BY_PFC.values() if c}
    assert used <= set(GROUPS)


def test_plaid_categories() -> None:
    assert plaid_mapping.map_category("TRANSPORTATION_GAS", "VERY_HIGH") == "fuel"
    assert plaid_mapping.map_category("TRANSPORTATION_GAS", "LOW") is None
    assert plaid_mapping.map_category("NEW_CODE", "HIGH") is None
    assert plaid_mapping.map_category(None, "HIGH") is None


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ("{key: a, any: ['tfr-to'], category: null, evidence: none}", "write phrases as"),
        ("{key: a, any: ['A'], accounts: [boat], category: null, evidence: none}", "account kind"),
        ("{key: a, any: [], category: null, evidence: none}", "at least 1"),
    ],
)
def test_pattern_file_is_checked(entry: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_patterns(f"patterns:\n  - {entry}\n")
    good = "{key: a, any: ['A'], category: null, evidence: none}"
    with pytest.raises(ValueError, match="twice"):
        parse_patterns(f"patterns:\n  - {good}\n  - {good}\n")
