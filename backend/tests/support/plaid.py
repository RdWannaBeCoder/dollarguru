"""A fake Plaid gateway with synthetic, Rivera-shaped responses (docs/specs/M1.3.md §9).

Written from Plaid's API reference, never captured from a real account. Amounts are Decimal, as
the real gateway decodes them. The fake keeps a call log so tests can assert what was asked.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from dollarguru.contexts.connectivity.infrastructure.plaid.gateway import (
    ExchangedItem,
    Json,
    LinkToken,
    PlaidApiError,
    PlaidEnv,
    PlaidTransportError,
)
from dollarguru.core.secrets import SecretValue

D = Decimal


def _balances(current: str, available: str | None = None, limit: str | None = None) -> Json:
    return {
        "current": D(current),
        "available": None if available is None else D(available),
        "limit": None if limit is None else D(limit),
        "iso_currency_code": "CAD",
        "unofficial_currency_code": None,
        "last_updated_datetime": None,
    }


ACCOUNTS: list[Json] = [
    {
        "account_id": "pl-acc-chq",
        "name": "Everyday Chequing",
        "official_name": "Lakeshore Everyday Chequing",
        "mask": "0917",
        "type": "depository",
        "subtype": "checking",
        "balances": _balances("3120.45", "3020.45"),
    },
    {
        "account_id": "pl-acc-cc",
        "name": "Lakeshore Rewards Visa",
        "official_name": None,
        "mask": "4410",
        "type": "credit",
        "subtype": "credit card",
        "balances": _balances("845.12", "4154.88", "5000.00"),
    },
    {
        "account_id": "pl-acc-tfsa",
        "name": "TFSA",
        "official_name": "Summit Invest TFSA",
        "mask": "2231",
        "type": "investment",
        "subtype": "tfsa",
        "balances": _balances("18250.33"),
    },
    {
        "account_id": "pl-acc-mtg",
        "name": "Mortgage",
        "official_name": "Cedar Mortgage 5-yr fixed",
        "mask": "7788",
        "type": "loan",
        "subtype": "mortgage",
        "balances": _balances("312450.00"),
    },
]


def _txn(
    tid: str,
    account: str,
    amount: str,
    day: str,
    name: str,
    *,
    merchant: str | None = None,
    pending: bool = False,
    pending_id: str | None = None,
) -> Json:
    return {
        "transaction_id": tid,
        "account_id": account,
        "amount": D(amount),
        "iso_currency_code": "CAD",
        "unofficial_currency_code": None,
        "date": day,
        "authorized_date": day,
        "authorized_datetime": None,
        "name": name,
        "merchant_name": merchant,
        "pending": pending,
        "pending_transaction_id": pending_id,
        "payment_channel": "in store",
        "personal_finance_category": {"primary": "GENERAL_MERCHANDISE", "detailed": "X"},
    }


# Three /transactions/sync pages from the first call, then nothing new. Page 3 posts the
# pending coffee, modifies the hydro bill and withdraws a duplicate Plaid sent earlier.
SYNC_PAGES: dict[str | None, Json] = {
    None: {
        "added": [
            _txn("pl-t1", "pl-acc-chq", "86.40", "2026-12-01", "FRESHCO #221", merchant="FreshCo"),
            _txn("pl-t2", "pl-acc-chq", "-2450.00", "2026-12-01", "PAYROLL NORTHBANK"),
            _txn("pl-t3", "pl-acc-cc", "54.99", "2026-12-02", "FITHUB MEMBERSHIP"),
        ],
        "modified": [],
        "removed": [],
        "next_cursor": "cur-1",
        "has_more": True,
    },
    "cur-1": {
        "added": [
            _txn("pl-t4", "pl-acc-chq", "142.17", "2026-12-03", "TORONTO HYDRO"),
            _txn("pl-t5", "pl-acc-cc", "6.25", "2026-12-04", "BALZACS", pending=True),
            _txn("pl-t6", "pl-acc-chq", "86.40", "2026-12-01", "FRESHCO #221 DUP"),
        ],
        "modified": [],
        "removed": [],
        "next_cursor": "cur-2",
        "has_more": True,
    },
    "cur-2": {
        "added": [
            _txn(
                "pl-t7",
                "pl-acc-cc",
                "6.25",
                "2026-12-05",
                "BALZACS",
                merchant="Balzac's Coffee",
                pending_id="pl-t5",
            ),
        ],
        "modified": [
            _txn("pl-t4", "pl-acc-chq", "142.71", "2026-12-03", "TORONTO HYDRO"),
        ],
        "removed": [{"transaction_id": "pl-t6", "account_id": "pl-acc-chq"}],
        "next_cursor": "cur-3",
        "has_more": False,
    },
    "cur-3": {
        "added": [],
        "modified": [],
        "removed": [],
        "next_cursor": "cur-3",
        "has_more": False,
    },
}

SECURITIES: list[Json] = [
    {
        "security_id": "sec-xeqt",
        "name": "iShares Core Equity ETF Portfolio",
        "ticker_symbol": "XEQT",
        "type": "etf",
        "iso_currency_code": "CAD",
        "close_price": D("31.82"),
    },
    {
        "security_id": "sec-cash",
        "name": "Canadian dollar",
        "ticker_symbol": "CUR:CAD",
        "type": "cash",
        "iso_currency_code": "CAD",
        "close_price": D("1"),
    },
]
HOLDINGS: list[Json] = [
    {
        "account_id": "pl-acc-tfsa",
        "security_id": "sec-xeqt",
        "quantity": D("562.123456"),
        "institution_price": D("31.82"),
        "institution_value": D("17886.77"),
        "cost_basis": D("15000.00"),
        "iso_currency_code": "CAD",
    },
    {
        "account_id": "pl-acc-tfsa",
        "security_id": "sec-cash",
        "quantity": D("363.56"),
        "institution_price": D("1"),
        "institution_value": D("363.56"),
        "cost_basis": None,
        "iso_currency_code": "CAD",
    },
]
INVESTMENT_TXNS: list[Json] = [
    {
        "investment_transaction_id": f"pl-inv-{n}",
        "account_id": "pl-acc-tfsa",
        "security_id": "sec-xeqt",
        "date": f"2026-1{n}-15",
        "name": "BUY XEQT",
        "type": "buy",
        "subtype": "buy",
        "quantity": D("10"),
        "price": D("30.10"),
        "amount": D("301.00"),
        "fees": D("0"),
        "iso_currency_code": "CAD",
    }
    for n in (0, 1, 2)
]
LIABILITIES: Json = {
    "credit": [
        {
            "account_id": "pl-acc-cc",
            "aprs": [{"apr_percentage": D("20.99"), "apr_type": "purchase_apr"}],
            "minimum_payment_amount": D("25.00"),
            "next_payment_due_date": "2026-12-28",
        }
    ],
    "mortgage": [
        {
            "account_id": "pl-acc-mtg",
            "interest_rate": {"percentage": D("4.39"), "type": "fixed"},
            "maturity_date": "2029-06-01",
            "next_monthly_payment": D("1987.54"),
        }
    ],
    "student": None,
}
PRODUCTS = ["investments", "liabilities", "transactions"]


@dataclass
class FakePlaid:
    """The Gateway protocol over the synthetic Item above."""

    env_value: PlaidEnv = PlaidEnv.SANDBOX
    products: list[str] = field(default_factory=lambda: list(PRODUCTS))
    consented: list[str] | None = None  # None: Plaid leaves the field out
    item_error: Json | None = None
    # method -> raised once
    errors: dict[str, PlaidApiError | PlaidTransportError] = field(default_factory=dict)
    inv_page: int = 2
    calls: list[tuple[str, Any]] = field(default_factory=list)
    removed: bool = False

    @property
    def env(self) -> PlaidEnv:
        return self.env_value

    def _maybe_fail(self, method: str) -> None:
        exc = self.errors.pop(method, None)
        if exc is not None:
            raise exc

    def _body(self, extra: Json) -> Json:
        return {"accounts": copy.deepcopy(ACCOUNTS), "request_id": "req-fake", **extra}

    async def create_link_token(
        self, *, client_user_id: str, access_token: SecretValue | None = None
    ) -> LinkToken:
        self.calls.append(("create_link_token", (client_user_id, access_token is not None)))
        self._maybe_fail("create_link_token")
        return LinkToken("link-sandbox-fake", datetime.fromisoformat("2030-01-01T00:00:00+00:00"))

    async def exchange_public_token(self, public_token: SecretValue) -> ExchangedItem:
        self.calls.append(("exchange_public_token", public_token.reveal()))
        self._maybe_fail("exchange_public_token")
        return ExchangedItem(SecretValue("access-sandbox-fake"), "item-fake-1")

    async def get_item(self, access_token: SecretValue) -> Json:
        self.calls.append(("get_item", None))
        self._maybe_fail("get_item")
        item = {
            "item_id": "item-fake-1",
            "products": list(self.products),
            "billed_products": list(self.products),
            "error": self.item_error,
        }
        if self.consented is not None:
            item["consented_products"] = list(self.consented)
        return {"item": item, "request_id": "req-fake"}

    async def remove_item(self, access_token: SecretValue) -> None:
        self.calls.append(("remove_item", None))
        self._maybe_fail("remove_item")
        self.removed = True

    async def get_accounts(self, access_token: SecretValue) -> Json:
        self.calls.append(("get_accounts", None))
        self._maybe_fail("get_accounts")
        return self._body({})

    async def sync_transactions(self, access_token: SecretValue, cursor: str | None) -> Json:
        self.calls.append(("sync_transactions", cursor))
        self._maybe_fail(f"sync_transactions:{cursor}")
        return self._body(copy.deepcopy(SYNC_PAGES[cursor]))

    async def refresh_transactions(self, access_token: SecretValue) -> None:
        self.calls.append(("refresh_transactions", None))
        self._maybe_fail("refresh_transactions")

    async def get_holdings(self, access_token: SecretValue) -> Json:
        self.calls.append(("get_holdings", None))
        self._maybe_fail("get_holdings")
        return self._body(
            {"holdings": copy.deepcopy(HOLDINGS), "securities": copy.deepcopy(SECURITIES)}
        )

    async def get_investment_transactions(
        self, access_token: SecretValue, start: date, end: date, offset: int
    ) -> Json:
        self.calls.append(("get_investment_transactions", (start, end, offset)))
        self._maybe_fail("get_investment_transactions")
        page = INVESTMENT_TXNS[offset : offset + self.inv_page]
        return self._body(
            {
                "investment_transactions": copy.deepcopy(page),
                "securities": copy.deepcopy(SECURITIES),
                "total_investment_transactions": len(INVESTMENT_TXNS),
            }
        )

    async def get_liabilities(self, access_token: SecretValue) -> Json:
        self.calls.append(("get_liabilities", None))
        self._maybe_fail("get_liabilities")
        return self._body({"liabilities": copy.deepcopy(LIABILITIES)})


def api_error(code: str, error_type: str = "ITEM_ERROR", status: int = 400) -> PlaidApiError:
    return PlaidApiError(
        status=status, error_type=error_type, error_code=code, request_id="req-fake"
    )
