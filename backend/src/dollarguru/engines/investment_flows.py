"""Which investment activity is money crossing the edge of the account (docs/specs/M1.4.md §3.2).

Pure. An investment account's activity mixes two things. Contributions, withdrawals and grants
move money into or out of the account: they are ledger rows, always `transfer`, never income or
spending. Everything else (buying a fund, a dividend, a fee) happens inside the account and is
already in its value, so booking it would count money twice. It stays a raw record for M2.1.

The booked direction comes from what the activity *is*, never from its sign. Plaid reports a
contribution that buys a fund in one step with a positive amount, like a purchase (`amount` of
InvestmentTransaction, plaid-python 49.0.0), and statements print amounts either way.

An activity this table does not know is not booked. Callers count those, so the table can be
extended instead of guessing.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from dollarguru.core.engine import EngineResult
from dollarguru.core.money import Money
from dollarguru.engines.merchant_names import words

ENGINE_VERSION = "investment_flows/3"


class Activity(StrEnum):
    """Our names for what a row on an investment account is. Statements use them directly."""

    CONTRIBUTION = "contribution"
    DEPOSIT = "deposit"
    WITHDRAWAL = "withdrawal"
    GRANT = "grant"  # government money paid into a plan (an RESP's CESG, for example)
    BUY = "buy"
    SELL = "sell"
    DIVIDEND = "dividend"
    INTEREST = "interest"
    REINVESTMENT = "reinvestment"
    FEE = "fee"
    TAX = "tax"
    POSITION_TRANSFER = "position_transfer"  # units moved, no money
    OTHER = "other"


class Flow(StrEnum):
    CONTRIBUTION = "contribution"  # in
    WITHDRAWAL = "withdrawal"  # out
    GRANT = "grant"  # in, and never one side of a transfer


_FLOW: Mapping[Activity, Flow | None] = {
    Activity.CONTRIBUTION: Flow.CONTRIBUTION,
    Activity.DEPOSIT: Flow.CONTRIBUTION,
    Activity.WITHDRAWAL: Flow.WITHDRAWAL,
    Activity.GRANT: Flow.GRANT,
    Activity.BUY: None,
    Activity.SELL: None,
    Activity.DIVIDEND: None,
    Activity.INTEREST: None,
    Activity.REINVESTMENT: None,
    Activity.FEE: None,
    Activity.TAX: None,
    Activity.POSITION_TRANSFER: None,
    Activity.OTHER: None,
}

# The code a booked row carries in `provider_category`, for engines/categorize.py. Ours, not
# Plaid's: its personal finance categories have no such names.
CODES: Mapping[Flow, str] = {
    Flow.CONTRIBUTION: "INVESTMENT_CONTRIBUTION",
    Flow.WITHDRAWAL: "INVESTMENT_WITHDRAWAL",
    Flow.GRANT: "INVESTMENT_GRANT",
}
GRANT_CODE = CODES[Flow.GRANT]
ALL_CODES = frozenset(CODES.values())

# Plaid's documented type and subtype pairs (https://plaid.com/docs/api/accounts/, read
# 2027-01-01). `cancel` is documented as no longer returned.
_A = Activity
_PLAID: Mapping[str, Mapping[str, Activity]] = {
    "buy": {
        "contribution": _A.CONTRIBUTION,  # money in that bought an asset in one step
        "buy": _A.BUY,
        "buy to cover": _A.BUY,
        "assignment": _A.BUY,
        "dividend reinvestment": _A.REINVESTMENT,
        "interest reinvestment": _A.REINVESTMENT,
        "long-term capital gain reinvestment": _A.REINVESTMENT,
        "short-term capital gain reinvestment": _A.REINVESTMENT,
    },
    "sell": {
        "distribution": _A.WITHDRAWAL,  # "outflow of assets from a tax-advantaged account"
        "sell": _A.SELL,
        "sell short": _A.SELL,
        "exercise": _A.SELL,
    },
    "cash": {
        "contribution": _A.CONTRIBUTION,
        "deposit": _A.DEPOSIT,
        "withdrawal": _A.WITHDRAWAL,
        "dividend": _A.DIVIDEND,
        "qualified dividend": _A.DIVIDEND,
        "non-qualified dividend": _A.DIVIDEND,
        "interest": _A.INTEREST,
        "long-term capital gain": _A.DIVIDEND,
        "short-term capital gain": _A.DIVIDEND,
        "unqualified gain": _A.DIVIDEND,
        "account fee": _A.FEE,
        "legal fee": _A.FEE,
        "management fee": _A.FEE,
        "margin expense": _A.FEE,
        "transfer fee": _A.FEE,
        "trust fee": _A.FEE,
        "tax": _A.TAX,
        "tax withheld": _A.TAX,
        "non-resident tax": _A.TAX,
        "pending credit": _A.OTHER,
        "pending debit": _A.OTHER,
    },
    "fee": {
        "account fee": _A.FEE,
        "legal fee": _A.FEE,
        "management fee": _A.FEE,
        "margin expense": _A.FEE,
        "miscellaneous fee": _A.FEE,
        "transfer fee": _A.FEE,
        "trust fee": _A.FEE,
        "adjustment": _A.OTHER,
        "dividend": _A.DIVIDEND,
        "qualified dividend": _A.DIVIDEND,
        "non-qualified dividend": _A.DIVIDEND,
        "interest": _A.INTEREST,
        "interest receivable": _A.INTEREST,
        "long-term capital gain": _A.DIVIDEND,
        "short-term capital gain": _A.DIVIDEND,
        "unqualified gain": _A.DIVIDEND,
        "stock distribution": _A.POSITION_TRANSFER,
        "return of principal": _A.OTHER,
        "tax": _A.TAX,
        "tax withheld": _A.TAX,
        "non-resident tax": _A.TAX,
        "pending credit": _A.OTHER,
        "pending debit": _A.OTHER,
    },
    "transfer": {
        "assignment": _A.POSITION_TRANSFER,
        "adjustment": _A.POSITION_TRANSFER,
        "exercise": _A.POSITION_TRANSFER,
        "expire": _A.POSITION_TRANSFER,
        "merger": _A.POSITION_TRANSFER,
        "request": _A.POSITION_TRANSFER,
        "send": _A.POSITION_TRANSFER,
        "spin off": _A.POSITION_TRANSFER,
        "split": _A.POSITION_TRANSFER,
        "stock distribution": _A.POSITION_TRANSFER,
        "trade": _A.POSITION_TRANSFER,
        "transfer": _A.POSITION_TRANSFER,
    },
}

# Plaid has no subtype for a grant, so a contribution or deposit worded like one is a grant:
# Canada Education Savings Grant, Canada Learning Bond, and the Quebec and B.C. equivalents.
_GRANT_WORDS = ("GRANT", "CESG", "CLB", "CANADA LEARNING BOND", "QESI", "BCTESG", "SUBVENTION")


def plaid_activity(
    type_: str | None,
    subtype: str | None,
    *,
    security_type: str | None = None,
    wording: str = "",
) -> Activity | None:
    """What a Plaid investment transaction is; None when the pair is missing or unknown.

    Some fund accounts (seen at Tangerine, 2027-01-02) send no contribution. They send three
    rows: a "transfer" of cash worded as a deposit, a second cash transfer that spends it, and
    the purchase. Only the first crosses the edge of the account. The wording decides, as their
    amounts run against Plaid's documented sign (the deposit is positive, the spending negative).
    A "deposit reversal" takes a deposit back out, so it is money leaving.
    """
    kind, sub = (type_ or "").strip().lower(), (subtype or "").strip().lower()
    said = words(wording).split()
    if (
        (kind, sub) == ("transfer", "transfer")
        and (security_type or "").strip().lower() == "cash"
        and "DEPOSIT" in said
    ):
        return Activity.WITHDRAWAL if "REVERSAL" in said else Activity.DEPOSIT
    return _PLAID.get(kind, {}).get(sub)


@dataclass(frozen=True, slots=True)
class Booked:
    """The ledger row an activity becomes."""

    flow: Flow
    amount: Money  # signed by the flow: money out is negative

    @property
    def code(self) -> str:
        return CODES[self.flow]


def book(
    activity: Activity | None,
    amount: Money,
    wording: str = "",
    *,
    from_outside: bool = False,
) -> EngineResult[Booked | None]:
    """The ledger row for one activity, or None when it stays inside the account.

    `from_outside`: a person said this purchase was paid from outside the account, so it is
    also a contribution (some fund statements print no separate contribution row).
    """
    flow = _FLOW[activity] if activity is not None else None
    if activity is Activity.BUY and from_outside:
        flow = Flow.CONTRIBUTION
    if flow is Flow.CONTRIBUTION and activity is not Activity.BUY:
        padded = f" {words(wording)} "
        if any(f" {w} " in padded for w in _GRANT_WORDS):
            flow = Flow.GRANT
    booked: Booked | None = None
    if flow is not None and not amount.is_zero():
        size = -amount if amount.is_negative() else amount
        booked = Booked(flow, -size if flow is Flow.WITHDRAWAL else size)
    return EngineResult[Booked | None].of(
        booked,
        engine_version=ENGINE_VERSION,
        inputs={
            "activity": activity,
            "amount": amount,
            "wording": wording,
            "from_outside": from_outside,
        },
    )
