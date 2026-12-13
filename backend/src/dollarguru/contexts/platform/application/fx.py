"""FX rates: the daily Bank of Canada refresh and rate lookups (docs/specs/M0.5.md §4.3).

Writes go through the dg_fx role (FxWriteStore); reads through the app role (FxReadStore).
Rates are facts: an existing (base, quote, as_of, source) row is never overwritten. If the Bank
revises a published value, the new value is reported (and audited by the caller), not stored.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Protocol

from dollarguru.contexts.platform.domain.fx_boc import Observation, parse_observations
from dollarguru.core.currency import Currency, CurrencyRegistry
from dollarguru.core.errors import FxError
from dollarguru.core.fx import FxRate, FxSource, cross

HOME = "CAD"
# The Bank of Canada's current daily series start on 2017-01-03 (after its 2017 methodology
# change). A first run on an empty table backfills from here.
BACKFILL_START = date(2017, 1, 3)
CHUNK_DAYS = 366
# How far back a lookup may fall to find the latest published rate (weekends, holidays, and a
# host that was asleep). Beyond this, the rate is reported unavailable instead of going stale.
MAX_STALENESS_DAYS = 7


class FxRateUnavailableError(FxError):
    """No published rate within MAX_STALENESS_DAYS of the requested date."""


class ValetSource(Protocol):
    async def daily_rates(self, start: date, end: date) -> object: ...


@dataclass(frozen=True, slots=True)
class Revision:
    base: str
    as_of: date
    stored: Decimal
    published: Decimal


class FxWriteStore(Protocol):
    async def currency_codes(self) -> set[str]: ...
    async def last_as_of(self, source: str) -> date | None: ...
    async def insert(self, observations: Sequence[Observation]) -> tuple[int, list[Revision]]: ...


@dataclass(slots=True)
class RefreshReport:
    start: date | None = None
    end: date | None = None
    inserted: int = 0
    unchanged: int = 0
    revisions: list[Revision] = field(default_factory=list[Revision])
    skipped_series: set[str] = field(default_factory=set[str])
    rejected: list[str] = field(default_factory=list[str])


async def refresh_boc(
    source: ValetSource,
    store: FxWriteStore,
    today: date,
    *,
    since: date | None = None,
    on_revisions: Callable[[list[Revision]], Awaitable[None]] | None = None,
) -> RefreshReport:
    """Fetch every BoC daily rate missing since the last stored date (or `since`) up to `today`.

    Safe to run any number of times: a run after a missed day (the Mac slept) catches up, and
    a repeat run inserts nothing.
    """
    report = RefreshReport()
    if since is None:
        last = await store.last_as_of(FxSource.BOC_VALET.value)
        since = BACKFILL_START if last is None else last + timedelta(days=1)
    if since > today:
        return report
    report.start, report.end = since, today
    known = await store.currency_codes() - {HOME}
    start = since
    while start <= today:
        end = min(start + timedelta(days=CHUNK_DAYS - 1), today)
        parsed = parse_observations(await source.daily_rates(start, end), known)
        inserted, revisions = await store.insert(parsed.observations)
        report.inserted += inserted
        report.unchanged += len(parsed.observations) - inserted - len(revisions)
        report.revisions.extend(revisions)
        report.skipped_series |= parsed.skipped_series
        report.rejected.extend(parsed.rejected)
        start = end + timedelta(days=1)
    if report.revisions and on_revisions is not None:
        await on_revisions(report.revisions)
    return report


# ---------------------------------------------------------------------------- reads


@dataclass(frozen=True, slots=True)
class StoredRate:
    base: str
    as_of: date
    rate: Decimal
    source_ref: str


class FxReadStore(Protocol):
    async def currencies(self) -> list[Currency]: ...
    async def boc_rates_to_cad(
        self, bases: Sequence[str], start: date, end: date
    ) -> list[StoredRate]: ...


@dataclass(frozen=True, slots=True)
class RateAnswer:
    rate: FxRate
    source_refs: tuple[str, ...]


async def currency_registry(store: FxReadStore) -> CurrencyRegistry:
    """The system currencies from the database (replaces core's built-in list at runtime)."""
    return CurrencyRegistry(await store.currencies())


async def rate_on(
    store: FxReadStore, registry: CurrencyRegistry, base: str, quote: str, on: date
) -> RateAnswer:
    """1 `base` in `quote` per the Bank of Canada on `on` or the latest business day before it.

    CAD pairs use the published rate (or its inverse); other pairs cross through CAD on a date
    both legs share, as core.fx.cross requires.
    """
    b, q = registry.resolve(base), registry.resolve(quote)
    if b == q:
        raise FxError("base and quote are the same currency")
    legs = [c.code for c in (b, q) if c.code != HOME]
    rows = await store.boc_rates_to_cad(legs, on - timedelta(days=MAX_STALENESS_DAYS), on)
    by_date: dict[date, dict[str, StoredRate]] = {}
    for r in rows:
        by_date.setdefault(r.as_of, {})[r.base] = r
    usable = [d for d, found in by_date.items() if all(code in found for code in legs)]
    if not usable:
        raise FxRateUnavailableError(
            f"no Bank of Canada rate for {base}/{quote} in the {MAX_STALENESS_DAYS} days to {on}"
        )
    day = max(usable)
    found = by_date[day]
    cad = registry.resolve(HOME)

    def to_cad(code: str) -> FxRate:
        r = found[code]
        return FxRate.published(registry.resolve(code), cad, day, r.rate, FxSource.BOC_VALET)

    if q.code == HOME:
        rate = to_cad(b.code)
    elif b.code == HOME:
        rate = to_cad(q.code).inverse()
    else:
        rate = cross(to_cad(b.code), to_cad(q.code).inverse())
    return RateAnswer(rate, tuple(found[c].source_ref for c in legs))
