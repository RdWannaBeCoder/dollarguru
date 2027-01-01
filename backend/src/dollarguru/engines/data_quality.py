"""Data quality checks on a linked account after each sync (FR-325, docs/specs/M1.1.md §3.9).

Pure. Each check looks at a small summary of the account and returns findings whose `detail`
holds only counts, dates and the provider's type code, never descriptions or account numbers.
Thresholds are product heuristics, explained next to each check.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import StrEnum
from uuid import UUID

from dollarguru.core.engine import EngineResult

ENGINE_VERSION = "data_quality/2"

# Account kinds where ordinary activity is money going out (purchases, interest). A feed that
# reports most of it as inflows has its sign convention backwards.
DEBT_KINDS = frozenset({"credit_card", "line_of_credit"})
LOAN_KINDS = frozenset({"loan", "mortgage"})
SIGN_SAMPLE = 30  # look at the most recent 30 transactions
SIGN_MIN_SAMPLE = 5  # too few transactions say nothing
SIGN_INFLOW_SHARE_PCT = 80  # at least 80% inflows on a card is not a normal month
# A loan whose balance has not moved and that saw no activity for 90 days is likely paid off
# at the lender and only stale here.
STALE_LIABILITY_DAYS = 90


class Check(StrEnum):
    INVERTED_SIGN = "inverted_sign"
    CURRENCY_MISMATCH = "currency_mismatch"
    STALE_LIABILITY = "stale_liability"
    MISSING_BALANCE = "missing_balance"
    UNMAPPED_SUBTYPE = "unmapped_subtype"


FIXABLE = frozenset({Check.INVERTED_SIGN})


@dataclass(frozen=True, slots=True)
class AccountSummary:
    account_id: UUID
    kind: str
    recent_amounts_minor: Sequence[int]  # newest first, posted transactions only
    currency_mismatches: int  # facts this sync skipped because of their currency
    latest_balance_minor: int | None
    balance_unchanged_since: date | None  # first day the latest balance value was seen
    last_activity_on: date | None
    provider_reports_closed: bool
    adapter_reports_balances: bool
    has_transactions: bool
    # The provider's type code that our mapping had to guess for, until a person confirms or
    # changes the type (M1.4 §3.1). "" when the provider sent none.
    guessed_type: str | None = None


@dataclass(frozen=True, slots=True)
class Finding:
    account_id: UUID
    check: Check
    detail: Mapping[str, object] = field(default_factory=dict[str, object])

    @property
    def fixable(self) -> bool:
        return self.check in FIXABLE


def _inverted(a: AccountSummary) -> Finding | None:
    if a.kind not in DEBT_KINDS:
        return None
    sample = list(a.recent_amounts_minor[:SIGN_SAMPLE])
    if len(sample) < SIGN_MIN_SAMPLE:
        return None
    inflows = sum(1 for x in sample if x > 0)
    if inflows * 100 < SIGN_INFLOW_SHARE_PCT * len(sample):
        return None
    return Finding(a.account_id, Check.INVERTED_SIGN, {"inflows": inflows, "sample": len(sample)})


def _currency(a: AccountSummary) -> Finding | None:
    if a.currency_mismatches == 0:
        return None
    return Finding(a.account_id, Check.CURRENCY_MISMATCH, {"skipped": a.currency_mismatches})


def _stale_liability(a: AccountSummary, as_of: date) -> Finding | None:
    if a.kind not in LOAN_KINDS or not a.latest_balance_minor:
        return None
    if a.provider_reports_closed:
        return Finding(a.account_id, Check.STALE_LIABILITY, {"reason": "closed_at_provider"})
    known = [d for d in (a.balance_unchanged_since, a.last_activity_on) if d is not None]
    quiet_since = max(known) if known else None
    if quiet_since is None or as_of - quiet_since < timedelta(days=STALE_LIABILITY_DAYS):
        return None
    return Finding(
        a.account_id,
        Check.STALE_LIABILITY,
        {"reason": "no_change", "quiet_since": quiet_since.isoformat()},
    )


def _missing_balance(a: AccountSummary) -> Finding | None:
    if a.adapter_reports_balances and a.has_transactions and a.latest_balance_minor is None:
        return Finding(a.account_id, Check.MISSING_BALANCE)
    return None


def _unmapped(a: AccountSummary) -> Finding | None:
    if a.guessed_type is None:
        return None
    return Finding(a.account_id, Check.UNMAPPED_SUBTYPE, {"subtype": a.guessed_type})


def run_checks(accounts: Sequence[AccountSummary], as_of: date) -> EngineResult[list[Finding]]:
    findings: list[Finding] = []
    for a in accounts:
        for found in (
            _inverted(a),
            _currency(a),
            _stale_liability(a, as_of),
            _missing_balance(a),
            _unmapped(a),
        ):
            if found is not None:
                findings.append(found)
    inputs = {"as_of": as_of, "accounts": [_summary_inputs(a) for a in accounts]}
    return EngineResult[list[Finding]].of(findings, engine_version=ENGINE_VERSION, inputs=inputs)


def _summary_inputs(a: AccountSummary) -> dict[str, object]:
    return {
        "account_id": a.account_id,
        "kind": a.kind,
        "recent": list(a.recent_amounts_minor[:SIGN_SAMPLE]),
        "currency_mismatches": a.currency_mismatches,
        "balance": a.latest_balance_minor,
        "unchanged_since": a.balance_unchanged_since,
        "last_activity_on": a.last_activity_on,
        "closed": a.provider_reports_closed,
        "balances": a.adapter_reports_balances,
        "has_txns": a.has_transactions,
        "guessed_type": a.guessed_type,
    }
