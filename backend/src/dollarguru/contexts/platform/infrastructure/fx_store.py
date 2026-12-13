"""SQL for fx_rate and currency (docs/specs/M0.5.md §4.1, §4.3).

`SqlFxWriteStore` runs on the dg_fx role, which can insert and read fx_rate and read currency,
nothing else. `SqlFxReadStore` runs on the app role (read-only on both tables).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import Date, Numeric, Text

from dollarguru.contexts.platform.application.fx import Revision, StoredRate
from dollarguru.contexts.platform.domain.fx_boc import Observation
from dollarguru.core.currency import Currency
from dollarguru.core.fx import FxSource

_BOC = FxSource.BOC_VALET.value

_INSERT = text(
    "INSERT INTO fx_rate (base, quote, as_of, rate, source, source_ref) "
    "SELECT b, 'CAD', d, r, :source, ref "
    "FROM unnest(:bases, :dates, :rates, :refs) AS t(b, d, r, ref) "
    "ON CONFLICT (base, quote, as_of, source) DO NOTHING "
    "RETURNING base, as_of"
).bindparams(
    bindparam("bases", type_=ARRAY(Text)),
    bindparam("dates", type_=ARRAY(Date)),
    bindparam("rates", type_=ARRAY(Numeric(18, 10))),
    bindparam("refs", type_=ARRAY(Text)),
)
_EXISTING = text(
    "SELECT base, as_of, rate FROM fx_rate WHERE quote = 'CAD' AND source = :source "
    "AND (base, as_of) IN (SELECT * FROM unnest(:bases, :dates))"
).bindparams(bindparam("bases", type_=ARRAY(Text)), bindparam("dates", type_=ARRAY(Date)))
_LAST = text("SELECT max(as_of) FROM fx_rate WHERE source = :source")
_CODES = text("SELECT code FROM currency")
_CURRENCIES = text("SELECT code, minor_units FROM currency ORDER BY code")
_TO_CAD = text(
    "SELECT base, as_of, rate, source_ref FROM fx_rate "
    "WHERE quote = 'CAD' AND source = :source AND base = ANY(:bases) "
    "AND as_of BETWEEN :start AND :end"
).bindparams(bindparam("bases", type_=ARRAY(Text)))


class SqlFxWriteStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def currency_codes(self) -> set[str]:
        return {r[0] for r in (await self._session.execute(_CODES)).all()}

    async def last_as_of(self, source: str) -> date | None:
        return (await self._session.execute(_LAST, {"source": source})).scalar_one_or_none()

    async def insert(self, observations: Sequence[Observation]) -> tuple[int, list[Revision]]:
        if not observations:
            return 0, []
        params = {
            "source": _BOC,
            "bases": [o.base for o in observations],
            "dates": [o.as_of for o in observations],
            "rates": [o.rate for o in observations],
            "refs": [o.source_ref for o in observations],
        }
        inserted = {(r.base, r.as_of) for r in (await self._session.execute(_INSERT, params)).all()}
        rest = [o for o in observations if (o.base, o.as_of) not in inserted]
        revisions: list[Revision] = []
        if rest:
            stored: dict[tuple[str, date], Decimal] = {
                (r.base, r.as_of): r.rate
                for r in (
                    await self._session.execute(
                        _EXISTING,
                        {
                            "source": _BOC,
                            "bases": [o.base for o in rest],
                            "dates": [o.as_of for o in rest],
                        },
                    )
                ).all()
            }
            # Compare by value: NUMERIC(18,10) pads "1.3712" to "1.3712000000".
            revisions = [
                Revision(o.base, o.as_of, stored[(o.base, o.as_of)], o.rate)
                for o in rest
                if (o.base, o.as_of) in stored and stored[(o.base, o.as_of)] != o.rate
            ]
        return len(inserted), revisions


class SqlFxReadStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def currencies(self) -> list[Currency]:
        rows = (await self._session.execute(_CURRENCIES)).all()
        return [Currency(r.code, r.minor_units) for r in rows]

    async def boc_rates_to_cad(
        self, bases: Sequence[str], start: date, end: date
    ) -> list[StoredRate]:
        rows = (
            await self._session.execute(
                _TO_CAD, {"source": _BOC, "bases": list(bases), "start": start, "end": end}
            )
        ).all()
        return [StoredRate(r.base, r.as_of, _unpad(r.rate), r.source_ref) for r in rows]


def _unpad(value: Decimal) -> Decimal:
    """Strip NUMERIC padding so 1.3712000000 reads as published (1.3712), never as 1E+1."""
    n = value.normalize()
    return n.quantize(Decimal(1)) if n.as_tuple().exponent > 0 else n  # type: ignore[operator]
