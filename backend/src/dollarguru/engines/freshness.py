"""Stale balances and balance at risk (FR-320, FR-322, NFR-036; docs/specs/M1.1.md §3.8).

Pure. A balance is stale when its latest observation is older than 72 hours. *Balance at risk*
is the absolute value of every linked account's latest balance that is stale or sits on a
connection that is not healthy, converted to the household's base currency with the dated rate
the caller supplies (FR-010). Manual accounts are labelled stale too, but are never "at risk":
there is no connection to repair.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from dollarguru.core.currency import Currency
from dollarguru.core.decimals import Rounding
from dollarguru.core.engine import EngineResult
from dollarguru.core.errors import FxError
from dollarguru.core.fx import FxRate, convert
from dollarguru.core.money import Money

ENGINE_VERSION = "freshness/2"
STALE_AFTER = timedelta(hours=72)
# An account whose only route is a statement file is refreshed once per statement cycle, not by
# a sync: one monthly cycle plus a few days to download the statement (M1.2 spec Q5). A 72 h
# window would mark every imported account out of date for most of the month.
FILE_STALE_AFTER = timedelta(days=35)


def is_stale(balance_as_of: datetime | None, as_of: datetime, *, file_only: bool = False) -> bool:
    """True when there is no balance or it is older than its window (72 h, or 35 days)."""
    window = FILE_STALE_AFTER if file_only else STALE_AFTER
    return balance_as_of is None or as_of - balance_as_of > window


@dataclass(frozen=True, slots=True)
class AccountBalance:
    account_id: UUID
    balance: Money | None
    balance_as_of: datetime | None
    linked: bool  # synced by a connection (not manual)
    connection_healthy: bool
    file_only: bool = False  # every live route is a statement import (35-day window)


@dataclass(frozen=True, slots=True)
class AtRisk:
    total: Money  # in the base currency
    account_ids: tuple[UUID, ...]
    rates: tuple[FxRate, ...]  # every rate used, so the total can be traced (FR-010)


def balance_at_risk(
    accounts: Sequence[AccountBalance],
    base: Currency,
    rates: Mapping[str, FxRate],
    as_of: datetime,
) -> EngineResult[AtRisk]:
    """Sum of |balance| of linked accounts that are stale or on an unhealthy connection.

    `rates` maps a currency code to its rate into `base` (1 code = rate base). A missing rate
    raises `FxError`: a total that silently left an account out would understate the risk.
    """
    total = Money.zero(base)
    ids: list[UUID] = []
    used: dict[str, FxRate] = {}
    for a in accounts:
        if not a.linked or a.balance is None:
            continue
        if a.connection_healthy and not is_stale(a.balance_as_of, as_of, file_only=a.file_only):
            continue
        amount = abs(a.balance)
        if amount.currency != base:
            rate = rates.get(amount.currency.code)
            if rate is None or rate.base != amount.currency or rate.quote != base:
                raise FxError(f"no {amount.currency.code}->{base.code} rate for balance at risk")
            amount = convert(amount, rate, Rounding.HALF_EVEN).result
            used[rate.base.code] = rate
        total += amount
        ids.append(a.account_id)
    value = AtRisk(total, tuple(ids), tuple(used[k] for k in sorted(used)))
    inputs = {
        "as_of": as_of,
        "base": base.code,
        "accounts": [
            {
                "id": a.account_id,
                "balance": a.balance,
                "at": a.balance_as_of,
                "linked": a.linked,
                "healthy": a.connection_healthy,
                "file_only": a.file_only,
            }
            for a in accounts
        ],
        "rates": {k: str(rates[k].rate) for k in sorted(rates)},
    }
    return EngineResult[AtRisk].of(value, engine_version=ENGINE_VERSION, inputs=inputs)
