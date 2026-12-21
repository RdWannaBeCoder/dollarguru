"""Plaid account type and subtype -> DollarGuru account kind (FR-002; docs/specs/M1.3.md §3.4).

Pure. Plaid reports `type` (depository, credit, loan, investment, other) and a `subtype`, which
for Canadian accounts includes the registered plans (tfsa, rrsp, resp, ...). The account kind
decides the asset/liability side and how balances are signed; the registered plan feeds
contribution room (M2.6). An unknown subtype falls back by type and is reported, so the table
can be extended instead of guessing.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

ENGINE_VERSION = "plaid_mapping/1"

# Plaid investment subtypes that are registered plans in Canada (or the US, for Phase 5),
# mapped to our `registered_plan` enum. Plaid's names: https://plaid.com/docs/api/accounts/
REGISTERED: Mapping[str, str] = {
    "tfsa": "TFSA",
    "rrsp": "RRSP",
    "resp": "RESP",
    "rrif": "RRIF",
    "lira": "LIRA",
    "lif": "LIF",
    "rdsp": "RDSP",
    "fhsa": "FHSA",
    "dpsp": "DPSP",
    "401k": "401K",
    "ira": "IRA",
    "roth": "ROTH_IRA",
    "hsa": "HSA",
    "529": "529",
}
# Locked-in or retirement plans that our enum has no member for: investment, no plan.
UNREGISTERED_INVESTMENT = frozenset(
    {
        "brokerage",
        "non-taxable brokerage account",
        "mutual fund",
        "gic",
        "cash isa",
        "stock plan",
        "trust",
        "lrsp",
        "lrif",
        "prif",
        "rlif",
        "sarsep",
        "sep ira",
        "simple ira",
        "pension",
        "retirement",
        "profit sharing plan",
        "other",
        "other annuity",
        "other insurance",
        "fixed annuity",
        "variable annuity",
        "life insurance",
        "education savings account",
        "health reimbursement arrangement",
        "keogh",
        "ugma",
        "utma",
        "crypto exchange",
        "non-custodial wallet",
        "403b",
        "457b",
        "401a",
        "roth 401k",
        "thrift savings plan",
        "isa",
        "sipp",
    }
)
DEPOSITORY = frozenset(
    {"checking", "savings", "cash management", "money market", "cd", "hsa", "prepaid", "ebt"}
)
LOAN: Mapping[str, str] = {
    "mortgage": "mortgage",
    "home equity": "line_of_credit",
    "line of credit": "line_of_credit",
    "overdraft": "line_of_credit",
    "auto": "loan",
    "student": "loan",
    "consumer": "loan",
    "construction": "loan",
    "business": "loan",
    "commercial": "loan",
    "loan": "loan",
    "other": "loan",
}
FALLBACK_BY_TYPE: Mapping[str, str] = {
    "depository": "depository",
    "credit": "credit_card",
    "loan": "loan",
    "investment": "investment",
    "brokerage": "investment",
}


@dataclass(frozen=True, slots=True)
class Mapped:
    kind: str  # an account_kind value
    registered_plan: str | None
    known: bool  # False: fell back by type (raise an `unmapped_subtype` finding)


def map_account(plaid_type: str | None, subtype: str | None) -> Mapped:
    t = (plaid_type or "").strip().lower()
    s = (subtype or "").strip().lower()
    if t in {"investment", "brokerage"}:
        if s in REGISTERED:
            return Mapped("investment", REGISTERED[s], known=True)
        return Mapped("investment", None, known=s in UNREGISTERED_INVESTMENT)
    if t == "depository":
        return Mapped("depository", None, known=s in DEPOSITORY)
    if t == "credit":
        return Mapped("credit_card", None, known=s in {"credit card", "paypal"})
    if t == "loan":
        return Mapped(LOAN.get(s, "loan"), None, known=s in LOAN)
    return Mapped(FALLBACK_BY_TYPE.get(t, "other_asset"), None, known=False)


def owed_is_positive(kind: str) -> bool:
    """Plaid reports what is owed on credit and loan accounts as a positive balance."""
    return kind in {"credit_card", "line_of_credit", "loan", "mortgage"}
