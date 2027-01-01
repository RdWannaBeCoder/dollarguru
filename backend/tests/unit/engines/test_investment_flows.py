"""Which investment activity becomes a ledger row, and its direction (M1.4 §3.2)."""

from __future__ import annotations

from datetime import date

import pytest
from hypothesis import given
from hypothesis import strategies as s

from dollarguru.contexts.documents.domain import statement_draft
from dollarguru.core.currency import CAD
from dollarguru.core.money import Money
from dollarguru.engines import categorize, investment_flows, plaid_mapping, transfers
from dollarguru.engines.categorize import PatternIndex, RowFacts
from dollarguru.engines.investment_flows import Activity, Flow, book, plaid_activity
from dollarguru.engines.merchant_names import MerchantIndex
from dollarguru.engines.transfers import AccountFacts, Evidence, out_category

# Plaid's documented pairs (spec §13). A pair added to the docs belongs here first.
DOCUMENTED = {
    "buy": "assignment|contribution|buy|buy to cover|dividend reinvestment|"
    "interest reinvestment|long-term capital gain reinvestment|"
    "short-term capital gain reinvestment",
    "sell": "distribution|exercise|sell|sell short",
    "cash": "account fee|contribution|deposit|dividend|interest|legal fee|"
    "long-term capital gain|management fee|margin expense|non-qualified dividend|"
    "non-resident tax|pending credit|pending debit|qualified dividend|short-term capital gain|"
    "tax|tax withheld|transfer fee|trust fee|unqualified gain|withdrawal",
    "fee": "account fee|adjustment|dividend|interest|interest receivable|"
    "long-term capital gain|legal fee|management fee|margin expense|non-qualified dividend|"
    "non-resident tax|pending credit|pending debit|qualified dividend|return of principal|"
    "short-term capital gain|stock distribution|tax|tax withheld|transfer fee|trust fee|"
    "unqualified gain|miscellaneous fee",
    "transfer": "assignment|adjustment|exercise|expire|merger|request|send|spin off|split|"
    "stock distribution|trade|transfer",
}
PAIRS = [(t, x) for t, names in DOCUMENTED.items() for x in names.split("|")]
CROSSES = {
    ("buy", "contribution"): Flow.CONTRIBUTION,
    ("cash", "contribution"): Flow.CONTRIBUTION,
    ("cash", "deposit"): Flow.CONTRIBUTION,
    ("cash", "withdrawal"): Flow.WITHDRAWAL,
    ("sell", "distribution"): Flow.WITHDRAWAL,
}
TEN = Money(1000, CAD)


@pytest.mark.parametrize(("type_", "subtype"), PAIRS)
def test_every_documented_pair_is_decided(type_: str, subtype: str) -> None:
    activity = plaid_activity(type_, subtype)
    assert activity is not None
    booked = book(activity, TEN).value
    assert (booked.flow if booked else None) == CROSSES.get((type_, subtype))


@pytest.mark.parametrize(
    ("type_", "subtype"), [(None, None), ("cash", None), ("cash", "new thing"), ("zzz", "buy")]
)
def test_an_unknown_pair_is_not_booked(type_: str | None, subtype: str | None) -> None:
    assert plaid_activity(type_, subtype) is None
    assert book(None, TEN).value is None


@pytest.mark.parametrize(
    ("security", "wording", "money_in", "expected"),
    [
        ("cash", "CASH DEPOSIT", True, Activity.DEPOSIT),
        ("Cash", "Deposit - cash", True, Activity.DEPOSIT),
        ("cash", "CASH", False, Activity.POSITION_TRANSFER),  # spends the deposit on the fund
        ("cash", "CASH DEPOSIT", False, Activity.POSITION_TRANSFER),
        ("cash", "CASH", True, Activity.POSITION_TRANSFER),
        ("cash", "DEPOSITARY CASH", True, Activity.POSITION_TRANSFER),
        ("etf", "DEPOSIT OF UNITS", True, Activity.POSITION_TRANSFER),
        (None, "CASH DEPOSIT", True, Activity.POSITION_TRANSFER),
    ],
)
def test_only_a_cash_deposit_makes_a_transfer_a_contribution(
    security: str | None, wording: str, money_in: bool, expected: Activity
) -> None:
    got = plaid_activity(
        "transfer", "transfer", security_type=security, wording=wording, money_in=money_in
    )
    assert got is expected
    other = plaid_activity(
        "transfer", "split", security_type="cash", wording=wording, money_in=True
    )
    assert other is Activity.POSITION_TRANSFER


@given(s.sampled_from(Activity), s.integers(-(10**12), 10**12), s.booleans())
def test_direction_never_depends_on_the_sign(a: Activity, minor: int, outside: bool) -> None:
    one = book(a, Money(minor, CAD), from_outside=outside).value
    other = book(a, Money(-minor, CAD), from_outside=outside).value
    assert one == other
    if one is not None:
        assert one.amount.is_negative() == (one.flow is Flow.WITHDRAWAL)
        assert abs(one.amount.amount_minor) == abs(minor) != 0


def test_a_purchase_paid_from_outside_is_a_contribution() -> None:
    assert book(Activity.BUY, -TEN).value is None
    booked = book(Activity.BUY, -TEN, "GRANT PARK FUND", from_outside=True).value
    assert booked is not None
    assert (booked.flow, booked.amount, booked.code) == (
        Flow.CONTRIBUTION,
        TEN,
        "INVESTMENT_CONTRIBUTION",
    )
    assert book(Activity.SELL, TEN, from_outside=True).value is None


@pytest.mark.parametrize("wording", ["CESG PAYMENT", "Canada Learning Bond", "GOV'T GRANT"])
def test_a_contribution_worded_like_a_grant_is_one(wording: str) -> None:
    booked = book(Activity.DEPOSIT, TEN, wording).value
    assert booked is not None
    assert booked.flow is Flow.GRANT


def test_envelope() -> None:
    a, b = book(Activity.BUY, TEN), book(Activity.BUY, TEN, from_outside=True)
    assert a.engine_version == "investment_flows/2"
    assert a.inputs_hash != b.inputs_hash


def test_statements_use_the_same_activity_names() -> None:
    allowed = statement_draft.SCHEMA["properties"]["rows"]["items"]["properties"]["activity"]
    assert set(allowed["enum"]) - {"none"} == {a.value for a in Activity}


# ------------------------------------------------------------------ categories and pairing


@pytest.mark.parametrize(
    ("code", "minor", "wording", "evidence"),
    [
        ("INVESTMENT_CONTRIBUTION", 5000, "CONTRIBUTION", Evidence.STRONG),
        ("INVESTMENT_WITHDRAWAL", -5000, "TFSA WITHDRAWAL", Evidence.STRONG),
        ("INVESTMENT_GRANT", 50000, "CONTRIBUTION CESG", Evidence.AGAINST),
    ],
)
def test_the_activity_beats_the_wording(
    code: str, minor: int, wording: str, evidence: Evidence
) -> None:
    import uuid  # noqa: PLC0415

    facts = RowFacts(
        account_id=uuid.UUID(int=1),
        account_kind="investment",
        amount=Money(minor, CAD),
        day=date(2026, 12, 1),
        wordings=(wording,),
        provider_category=code,
        provider_confidence="VERY_HIGH",
    )
    tfsa = categorize.Pattern("tfsa", ("TFSA", "CONTRIBUTION"), "savings_tfsa", Evidence.STRONG)
    groups = {"transfer": "transfer", "savings_tfsa": "savings", "uncategorized": "uncategorized"}
    signals = categorize.read_signals(facts, PatternIndex([tfsa]), MerchantIndex([]), groups)
    assert signals.evidence is evidence
    decision = categorize.decide(facts, signals, [], groups).value
    assert (decision.category, decision.kind, decision.needs_review) == (
        "transfer",
        "transfer",
        False,
    )


def test_codes_map_to_transfer() -> None:
    for code in investment_flows.ALL_CODES:
        assert plaid_mapping.map_category(code, "VERY_HIGH") == "transfer"


@pytest.mark.parametrize(
    ("plan", "worded", "expected"),
    [
        (None, "savings_tfsa", "savings_tfsa"),  # the plan the wording names is kept
        (None, "savings_non_registered", "savings_non_registered"),
        (None, "transfer", "savings_non_registered"),
        (None, None, "savings_non_registered"),
        ("RESP", "savings_tfsa", "savings_resp"),  # what the account is wins
    ],
)
def test_out_category_keeps_a_worded_plan(
    plan: str | None, worded: str | None, expected: str
) -> None:
    source, target = AccountFacts("depository"), AccountFacts("investment", plan)
    assert out_category(source, target, worded) == expected
    assert {"savings_tfsa", "savings_resp"} <= transfers.PLAN_CATEGORIES
