"""The one definition of a spending row (INV-09; docs/specs/M1.9.md §3.1).

Budgets read their rows here, and so will insights, MCP and reports, so "spending" means the same
everywhere. A row is one split of a current transaction that is not marked "leave out", in the
household's currency, and in an account everyone in the household sees: otherwise the number
would differ between people, or give away an amount someone can't see (M1.12 §3.4). Which groups
count is the reader's choice (`engines/budgets.py`); nothing here adds anything up.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.ledger.application.classification import CategoryRow
from dollarguru.contexts.platform.application.fx import (
    MAX_STALENESS_DAYS,
    FxRateUnavailableError,
    FxReadStore,
    StoredRate,
    currency_registry,
    rate_on,
)
from dollarguru.core.currency import Currency
from dollarguru.core.decimals import Rounding
from dollarguru.core.fx import FxRate, convert
from dollarguru.core.money import Money


@dataclass(frozen=True, slots=True)
class Wanted:
    """Rows from `first_day` on, and besides them any with these tags or ids, of any day."""

    first_day: date | None = None
    tags: frozenset[str] = frozenset()
    txn_ids: frozenset[UUID] = frozenset()


@dataclass(frozen=True, slots=True)
class SpendingRow:
    txn_id: UUID
    line_no: int
    day: date  # posted, or authorized while it is pending
    amount: Money  # signed: money out is negative
    category_id: UUID
    category_key: str | None
    group: str
    pending: bool
    business: bool  # marked business, or belongs to a rental property
    account_id: UUID
    merchant_key: str | None
    tags: frozenset[str]


@dataclass(frozen=True, slots=True)
class Spending:
    currency: Currency
    rows: tuple[SpendingRow, ...]
    # Transactions in another currency without a Bank of Canada rate; they are in no total.
    unconverted: frozenset[UUID]
    history_from: date | None  # the first day the ledger has


class SpendingStore(Protocol):
    async def base_currency(self) -> Currency: ...
    async def history_from(self) -> date | None: ...
    async def spending_rows(self, wanted: Wanted) -> list[SpendingRow]: ...
    async def categories(self) -> list[CategoryRow]: ...
    async def account_names(self) -> Mapping[UUID, str]: ...
    async def shared_accounts(self) -> set[UUID]:
        """Those everyone in the household sees; only their rows are spending here."""
        ...

    async def is_shared(self, txn_id: UUID) -> bool: ...
    async def current_ids(self, txn_ids: Sequence[UUID]) -> Mapping[UUID, UUID]:
        """Each id with the transaction that stands for it now: itself, or what replaced it."""
        ...


@dataclass(slots=True)
class _Loaded:
    """Rates read once for a whole range, behind the store `rate_on` expects."""

    source: FxReadStore
    known: list[Currency]
    rates: dict[tuple[str, date], StoredRate] = field(default_factory=dict)

    async def currencies(self) -> list[Currency]:
        return self.known

    async def boc_rates_to_cad(
        self, bases: Sequence[str], start: date, end: date
    ) -> list[StoredRate]:
        days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
        return [r for b in bases for d in days if (r := self.rates.get((b, d))) is not None]


async def _in_base(
    rows: Sequence[SpendingRow], base: Currency, fx: FxReadStore
) -> tuple[list[SpendingRow], set[UUID]]:
    foreign = [r for r in rows if r.amount.currency != base]
    if not foreign:
        return list(rows), set()
    loaded = _Loaded(fx, await fx.currencies())
    registry = await currency_registry(loaded)
    days = [r.day for r in foreign]
    codes = sorted({r.amount.currency.code for r in foreign} | {base.code})
    for rate in await fx.boc_rates_to_cad(
        codes, min(days) - timedelta(days=MAX_STALENESS_DAYS), max(days)
    ):
        loaded.rates[(rate.base, rate.as_of)] = rate
    found: dict[tuple[str, date], FxRate | None] = {}
    for key in {(r.amount.currency.code, r.day) for r in foreign}:
        try:
            found[key] = (await rate_on(loaded, registry, key[0], base.code, key[1])).rate
        except FxRateUnavailableError:
            found[key] = None
    out: list[SpendingRow] = []
    missing: set[UUID] = set()
    for r in rows:
        if r.amount.currency == base:
            out.append(r)
            continue
        fx_rate = found[(r.amount.currency.code, r.day)]
        if fx_rate is None:
            missing.add(r.txn_id)
        else:
            out.append(replace(r, amount=convert(r.amount, fx_rate, Rounding.HALF_EVEN).result))
    return out, missing


async def load(store: SpendingStore, fx: FxReadStore, wanted: Wanted) -> Spending:
    base = await store.base_currency()
    rows, missing = await _in_base(await store.spending_rows(wanted), base, fx)
    return Spending(base, tuple(rows), frozenset(missing), await store.history_from())
