"""Plaid's wire format -> raw items and ledger facts (docs/specs/M1.3.md §3.4). Pure.

The fetch side turns Plaid JSON (already parsed with `Decimal`s by the gateway) into raw items
whose payloads are JSON-safe: every number is stored as a decimal string, so a raw record
re-projected years later gives the same facts (no float ever touches money).

Sign conventions, because Plaid's differ from ours:

* Plaid transaction `amount` is positive when money leaves the account; ours is negative.
* Plaid balances on credit and loan accounts are positive amounts owed; our liability
  balances are negative.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from dollarguru.contexts.connectivity.domain.adapter import (
    AccountSeen,
    BalanceFact,
    LedgerFact,
    RawItem,
    TxnFact,
    TxnRemoval,
)
from dollarguru.core.currency import DEFAULT_CURRENCIES
from dollarguru.core.decimals import Rounding
from dollarguru.core.money import Money
from dollarguru.engines import investment_flows, plaid_mapping
from dollarguru.engines.connection_health import ErrorCode

PLAID_VERSION = "plaid/4"  # bump when project() output changes (stored on each sync run)

type Json = Mapping[str, Any]

# Plaid error codes -> our normalised ErrorCode (M1.1 §3.1). Anything not listed is a
# provider_error (retried with backoff). https://plaid.com/docs/errors/
AUTH_REQUIRED = frozenset(
    {"ITEM_LOGIN_REQUIRED", "INVALID_CREDENTIALS", "INVALID_UPDATED_USERNAME", "ITEM_LOCKED"}
)
MFA_REQUIRED = frozenset(
    {"INSUFFICIENT_CREDENTIALS", "INVALID_MFA", "INVALID_SEND_METHOD", "USER_SETUP_REQUIRED"}
)
CONSENT_REVOKED = frozenset(
    {
        "ITEM_NOT_FOUND",
        "ACCESS_NOT_GRANTED",
        "INVALID_ACCESS_TOKEN",
        "USER_PERMISSION_REVOKED",
        "ITEM_CONCURRENTLY_DELETED",
    }
)
INSTITUTION_DOWN = frozenset(
    {"INSTITUTION_DOWN", "INSTITUTION_NOT_RESPONDING", "INSTITUTION_NOT_AVAILABLE"}
)
BAD_DATA = frozenset(
    {"NO_ACCOUNTS", "INSTITUTION_NO_LONGER_SUPPORTED", "INSTITUTION_NOT_SUPPORTED"}
)
# A product the Item does not have, or an institution without it: skip it for this Item.
PRODUCT_MISSING = frozenset(
    {
        "PRODUCTS_NOT_SUPPORTED",
        "PRODUCT_NOT_ENABLED",
        "NO_INVESTMENT_ACCOUNTS",
        "NO_LIABILITY_ACCOUNTS",
        "NO_INVESTMENT_AUTH_ACCOUNTS",
        "INVALID_PRODUCT",
    }
)
MUTATION_DURING_PAGINATION = "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"
# Plaid's refusal when the Trial plan's Item cap is reached (RATE_LIMIT_EXCEEDED, HTTP 429;
# plaid.com/docs/errors/rate-limit-exceeded, checked 2026-12-20). It can also reach the app as
# a Link exit error. The session ends `item_limit` and the app offers statement import.
ITEM_LIMIT = frozenset({"TRIAL_CONNECTION_LIMIT"})


_ERROR_GROUPS: tuple[tuple[frozenset[str], ErrorCode], ...] = (
    (AUTH_REQUIRED, ErrorCode.AUTH_REQUIRED),
    (MFA_REQUIRED, ErrorCode.MFA_REQUIRED),
    (CONSENT_REVOKED, ErrorCode.CONSENT_REVOKED),
    (INSTITUTION_DOWN, ErrorCode.INSTITUTION_DOWN),
    (BAD_DATA, ErrorCode.BAD_DATA),
)


def error_code(plaid_code: str | None, plaid_type: str | None) -> ErrorCode:
    code = plaid_code or ""
    for codes, ours in _ERROR_GROUPS:
        if code in codes:
            return ours
    if plaid_type == "RATE_LIMIT_EXCEEDED":
        return ErrorCode.RATE_LIMITED
    return ErrorCode.PROVIDER_ERROR


def is_item_limit(plaid_code: str | None, plaid_type: str | None) -> bool:
    del plaid_type  # the code alone identifies it
    return (plaid_code or "") in ITEM_LIMIT


# ------------------------------------------------------------------------------ JSON helpers


def json_safe(value: object) -> object:
    """Decimals as strings, recursively; everything else as JSON already allows."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, Mapping):
        return {str(k): json_safe(v) for k, v in value.items()}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    if isinstance(value, list | tuple):
        return [json_safe(v) for v in value]  # pyright: ignore[reportUnknownVariableType]
    return value


def _str(value: object) -> str | None:
    return str(value) if value is not None and value != "" else None


def _money(value: object, currency_code: str) -> Money:
    currency = DEFAULT_CURRENCIES.resolve(currency_code)
    # Plaid amounts have cents in practice; a rare third decimal (fuel, FX) rounds half-even,
    # the banker's rounding the rest of the ledger uses for provider amounts.
    return Money.of(Decimal(str(value)), currency, Rounding.HALF_EVEN)


def _currency(obj: Json) -> str | None:
    # `unofficial_currency_code` (crypto, loyalty points) is never booked as money.
    return _str(obj.get("iso_currency_code"))


def _day(value: object) -> date | None:
    text = _str(value)
    return date.fromisoformat(text[:10]) if text else None


def _instant(value: object) -> datetime | None:
    text = _str(value)
    if not text:
        return None
    if "T" not in text and " " not in text:  # a date: start of the day, UTC
        d = date.fromisoformat(text)
        return datetime(d.year, d.month, d.day, tzinfo=UTC)
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


# ------------------------------------------------------------------------------ fetch side


def account_seen(account: Json) -> AccountSeen | None:
    currency = _currency(account.get("balances") or {})
    ext = _str(account.get("account_id"))
    if ext is None or currency is None:
        return None
    mapped = plaid_mapping.map_account(_str(account.get("type")), _str(account.get("subtype")))
    return AccountSeen(
        external_account_id=ext,
        name=_str(account.get("official_name")) or _str(account.get("name")) or "Account",
        kind=mapped.kind,
        currency=currency,
        mask=_str(account.get("mask")),
        subtype=_str(account.get("subtype")),
        registered_plan=mapped.registered_plan,
        type_known=mapped.known,
    )


def balance_item(account: Json, observed_at: datetime) -> RawItem | None:
    """One balance observation per account and hour (Plaid's balances are cached snapshots)."""
    ext = _str(account.get("account_id"))
    balances = account.get("balances") or {}
    if ext is None or _currency(balances) is None or balances.get("current") is None:
        return None
    as_of = _instant(balances.get("last_updated_datetime")) or observed_at.replace(
        minute=0, second=0, microsecond=0
    )
    payload = {
        "account_id": ext,
        "type": account.get("type"),
        "subtype": account.get("subtype"),
        "as_of": as_of.isoformat(),
        "balances": json_safe(balances),
    }
    return RawItem("balance", f"{ext}@{as_of.isoformat()}", payload, observed_at)


def txn_items(page: Json, observed_at: datetime) -> list[RawItem]:
    """`added` and `modified` as txn records; `removed` as removal records (same external id)."""
    items: list[RawItem] = []
    for key in ("added", "modified"):
        for t in page.get(key) or []:
            ext = _str(t.get("transaction_id"))
            if ext is not None:
                items.append(RawItem("txn", ext, json_safe(t), observed_at))  # pyright: ignore[reportArgumentType]
    for r in page.get("removed") or []:
        ext = _str(r.get("transaction_id"))
        if ext is not None:
            payload = {"removed": True, "transaction_id": ext, "account_id": r.get("account_id")}
            items.append(RawItem("txn", ext, payload, observed_at))
    return items


def holding_items(body: Json, observed_at: datetime) -> list[RawItem]:
    securities = {
        s.get("security_id"): s for s in body.get("securities") or [] if s.get("security_id")
    }
    day = observed_at.date().isoformat()
    items: list[RawItem] = []
    for h in body.get("holdings") or []:
        acct, sec = _str(h.get("account_id")), _str(h.get("security_id"))
        if acct is None or sec is None:
            continue
        payload = {
            "account_id": acct,
            "holding": json_safe(h),
            "security": json_safe(securities.get(sec) or {}),
        }
        items.append(RawItem("holding", f"{acct}|{sec}@{day}", payload, observed_at))
    return items


def activity_items(body: Json, observed_at: datetime) -> list[RawItem]:
    securities = {
        s.get("security_id"): s for s in body.get("securities") or [] if s.get("security_id")
    }
    items: list[RawItem] = []
    for t in body.get("investment_transactions") or []:
        ext = _str(t.get("investment_transaction_id"))
        if ext is None:
            continue
        payload = {
            "activity": json_safe(t),
            "security": json_safe(securities.get(t.get("security_id")) or {}),
        }
        items.append(RawItem("activity", ext, payload, observed_at))
    return items


def liability_items(body: Json, observed_at: datetime) -> list[RawItem]:
    day = observed_at.date().isoformat()
    items: list[RawItem] = []
    liabilities = body.get("liabilities") or {}
    for kind in ("credit", "mortgage", "student"):
        for detail in liabilities.get(kind) or []:
            acct = _str(detail.get("account_id"))
            if acct is None:
                continue
            payload = {"kind": kind, "account_id": acct, "detail": json_safe(detail)}
            items.append(RawItem("liability", f"{kind}|{acct}@{day}", payload, observed_at))
    return items


# ------------------------------------------------------------------------------ cursor


@dataclass(frozen=True, slots=True)
class Cursor:
    """`connection.cursor` for a Plaid connection: where the run is, so a crash after page N
    resumes at N+1 (NFR-034), and what earlier runs already stored."""

    txn: str | None = None  # Plaid's /transactions/sync cursor
    stage: str | None = None  # None: a new run starts here; else STAGES (mid-run)
    inv_from: date | None = None  # investment transactions fetched up to this day
    inv_off: int = 0  # mid-run: investment transactions already read in this run
    # Days each optional product was last asked for, whether or not it answered: each is asked
    # once a day, plus on Sync now (M1.4 §3.3).
    hold_on: date | None = None
    inv_on: date | None = None  # investment activity
    liab_on: date | None = None
    bal: Mapping[str, str] = field(default_factory=dict)  # account -> last balance as_of stored
    skip: tuple[str, ...] = ()  # optional products this Item does not have

    def dump(self) -> str:
        return json.dumps(
            {
                "txn": self.txn,
                "stage": self.stage,
                "inv_from": self.inv_from.isoformat() if self.inv_from else None,
                "inv_off": self.inv_off,
                "hold_on": self.hold_on.isoformat() if self.hold_on else None,
                "inv_on": self.inv_on.isoformat() if self.inv_on else None,
                "liab_on": self.liab_on.isoformat() if self.liab_on else None,
                "bal": dict(sorted(self.bal.items())),
                "skip": sorted(self.skip),
            },
            sort_keys=True,
        )

    @classmethod
    def load(cls, text: str | None) -> Cursor:
        if not text:
            return cls()
        data = json.loads(text)
        stage = data.get("stage")
        return cls(
            txn=data.get("txn"),
            stage=stage if stage in STAGES else None,
            inv_from=_day(data.get("inv_from")),
            inv_off=int(data.get("inv_off") or 0),
            hold_on=_day(data.get("hold_on")),
            inv_on=_day(data.get("inv_on")),
            liab_on=_day(data.get("liab_on")),
            bal={str(k): str(v) for k, v in (data.get("bal") or {}).items()},
            skip=tuple(sorted(data.get("skip") or ())),
        )

    def new_balances(self, items: Sequence[RawItem]) -> tuple[list[RawItem], Cursor]:
        """Drop balance snapshots already stored (same account and as_of): Plaid repeats its
        cached balances on every call, and a repeat carries nothing new."""
        kept: list[RawItem] = []
        bal = dict(self.bal)
        for item in items:
            if item.kind == "balance":
                account, as_of = str(item.payload["account_id"]), str(item.payload["as_of"])
                if bal.get(account) == as_of:
                    continue
                bal[account] = as_of
            kept.append(item)
        return kept, replace(self, bal=bal)


STAGES = frozenset({"inv", "inv_txn", "liab", "end"})


# ------------------------------------------------------------------------------ project (pure)


def project(item: RawItem) -> Sequence[LedgerFact]:
    p = item.payload
    if item.kind == "txn":
        return _project_txn(p)
    if item.kind == "balance":
        return _project_balance(p)
    if item.kind == "activity":
        return _project_activity(p)
    # holding, liability: stored for M2.1 / M2.4, no ledger facts yet.
    return []


def _project_activity(p: Json) -> Sequence[LedgerFact]:
    """Money into or out of an investment account; anything inside it stays raw (M1.4 §3.2)."""
    t = p.get("activity") or {}
    account, ext = _str(t.get("account_id")), _str(t.get("investment_transaction_id"))
    currency, day = _currency(t), _day(t.get("date"))
    if account is None or ext is None or currency is None or day is None:
        return []
    if t.get("amount") is None:
        return []
    name = _str(t.get("name")) or ""
    amount = _money(t["amount"], currency)
    kind = investment_flows.plaid_activity(
        _str(t.get("type")),
        _str(t.get("subtype")),
        security_type=_str((p.get("security") or {}).get("type")),
        wording=name,
        money_in=amount.is_negative(),  # Plaid: negative is cash arriving in the account
    )
    booked = investment_flows.book(kind, amount, name).value
    if booked is None:
        return []
    return [
        TxnFact(
            external_account_id=account,
            external_id=f"investment:{ext}",  # not one of /transactions/sync's ids
            amount=booked.amount,
            description=name or booked.flow.value.capitalize(),
            posted_on=day,
            kind="transfer",
            bank_description=name or None,
            provider_category=booked.code,
            provider_confidence="VERY_HIGH",  # Plaid says what it is, not a guess from wording
        )
    ]


def _project_txn(p: Json) -> Sequence[LedgerFact]:
    account = _str(p.get("account_id"))
    ext = _str(p.get("transaction_id"))
    if account is None or ext is None:
        return []
    if p.get("removed"):
        return [TxnRemoval(account, ext)]
    currency = _currency(p)
    if currency is None or p.get("amount") is None:
        return []
    pending = bool(p.get("pending"))
    category = p.get("personal_finance_category") or {}
    authorized = _instant(p.get("authorized_datetime")) or _instant(p.get("authorized_date"))
    return [
        TxnFact(
            external_account_id=account,
            external_id=ext,
            amount=-_money(p["amount"], currency),
            description=_str(p.get("merchant_name")) or _str(p.get("name")) or "",
            posted_on=None if pending else _day(p.get("date")),
            authorized_at=authorized,
            pending_ref=_str(p.get("pending_transaction_id")),
            bank_description=_str(p.get("original_description")) or _str(p.get("name")),
            provider_merchant=_str(p.get("merchant_name")),
            provider_category=_str(category.get("detailed")),
            provider_confidence=_str(category.get("confidence_level")),
        )
    ]


def _project_balance(p: Json) -> Sequence[LedgerFact]:
    account = _str(p.get("account_id"))
    balances = p.get("balances") or {}
    currency = _currency(balances)
    as_of = _instant(p.get("as_of"))
    if account is None or currency is None or as_of is None or balances.get("current") is None:
        return []
    mapped = plaid_mapping.map_account(_str(p.get("type")), _str(p.get("subtype")))
    current = _money(balances["current"], currency)
    owed = plaid_mapping.owed_is_positive(mapped.kind)
    available = None
    limit = None
    if owed:
        current = -current
        if balances.get("limit") is not None:
            limit = _money(balances["limit"], currency)
    elif balances.get("available") is not None:
        available = _money(balances["available"], currency)
    return [
        BalanceFact(
            external_account_id=account,
            as_of=as_of,
            current=current,
            available=available,
            limit=limit,
        )
    ]
