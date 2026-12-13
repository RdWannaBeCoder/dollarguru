"""SQL read side of reference data, on the app role inside the caller's household scope.

Categories come back as the system taxonomy plus the current household's own rows: the
category RLS policy (migration 0001_core, F1) does the filtering.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.application.reference import (
    CategoryView,
    CurrencyView,
    InstitutionView,
)

_CURRENCIES = text("SELECT code, name, minor_units FROM currency ORDER BY code")
_INSTITUTIONS = text(
    "SELECT id, key, name, kind, country, website, routing FROM institution ORDER BY name, key"
)
_CATEGORIES = text(
    "SELECT id, key, name, grp::text AS grp, parent_id, tax_hint, household_id IS NULL AS system, "
    "archived FROM category ORDER BY household_id NULLS FIRST, name, id"
)


class SqlReferenceStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def currencies(self) -> list[CurrencyView]:
        rows = (await self._session.execute(_CURRENCIES)).all()
        return [CurrencyView(r.code, r.name, r.minor_units) for r in rows]

    async def institutions(self) -> list[InstitutionView]:
        rows = (await self._session.execute(_INSTITUTIONS)).all()
        return [
            InstitutionView(r.id, r.key, r.name, r.kind, r.country, r.website, tuple(r.routing))
            for r in rows
        ]

    async def categories(self) -> list[CategoryView]:
        rows = (await self._session.execute(_CATEGORIES)).all()
        return [
            CategoryView(r.id, r.key, r.name, r.grp, r.parent_id, r.tax_hint, r.system, r.archived)
            for r in rows
        ]
