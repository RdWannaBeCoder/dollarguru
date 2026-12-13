"""SQL side of the reference-data loader. Runs as dg_owner in system scope (spec §4.4).

Every write is an upsert keyed on the stable id, and only touches a row when something changed,
so a second load of the same files reports zero changes. Nothing is ever deleted.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import Text, Uuid

from dollarguru.contexts.platform.domain.refdata import (
    CategoryRow,
    CurrencySeed,
    InstitutionSeed,
    MerchantSeed,
    reference_id,
)

# `xmax = 0` is true for a freshly inserted row and false for an updated one.
_CURRENCY = text(
    "INSERT INTO currency (code, name, minor_units) VALUES (:code, :name, :minor_units) "
    "ON CONFLICT (code) DO UPDATE SET name = EXCLUDED.name, minor_units = EXCLUDED.minor_units "
    "WHERE (currency.name, currency.minor_units) IS DISTINCT FROM "
    "(EXCLUDED.name, EXCLUDED.minor_units) "
    "RETURNING (xmax = 0) AS inserted"
)
_INSTITUTION = text(
    "INSERT INTO institution (id, key, name, country, kind, website, routing, meta) "
    "VALUES (:id, :key, :name, :country, :kind, :website, :routing, :meta) "
    "ON CONFLICT (id) DO UPDATE SET key = EXCLUDED.key, name = EXCLUDED.name, "
    "country = EXCLUDED.country, kind = EXCLUDED.kind, website = EXCLUDED.website, "
    "routing = EXCLUDED.routing, meta = EXCLUDED.meta "
    "WHERE (institution.key, institution.name, institution.country, institution.kind, "
    "institution.website, institution.routing, institution.meta) IS DISTINCT FROM "
    "(EXCLUDED.key, EXCLUDED.name, EXCLUDED.country, EXCLUDED.kind, EXCLUDED.website, "
    "EXCLUDED.routing, EXCLUDED.meta) "
    "RETURNING (xmax = 0) AS inserted"
).bindparams(bindparam("routing", type_=JSONB), bindparam("meta", type_=JSONB))
_CATEGORY = text(
    "INSERT INTO category (id, household_id, key, parent_id, name, grp, tax_hint, archived) "
    "VALUES (:id, NULL, :key, :parent_id, :name, CAST(:grp AS category_group), :tax_hint, false) "
    "ON CONFLICT (id) DO UPDATE SET key = EXCLUDED.key, parent_id = EXCLUDED.parent_id, "
    "name = EXCLUDED.name, grp = EXCLUDED.grp, tax_hint = EXCLUDED.tax_hint, archived = false "
    "WHERE (category.key, category.parent_id, category.name, category.grp, category.tax_hint, "
    "category.archived) IS DISTINCT FROM (EXCLUDED.key, EXCLUDED.parent_id, EXCLUDED.name, "
    "EXCLUDED.grp, EXCLUDED.tax_hint, false) "
    "RETURNING (xmax = 0) AS inserted"
)
_MERCHANT = text(
    "INSERT INTO merchant (id, key, canonical_name, aliases, mcc, country, default_category_id, "
    "is_subscription_capable) VALUES (:id, :key, :name, :aliases, :mcc, :country, "
    ":category_id, :subscription) "
    "ON CONFLICT (id) DO UPDATE SET key = EXCLUDED.key, canonical_name = EXCLUDED.canonical_name, "
    "aliases = EXCLUDED.aliases, mcc = EXCLUDED.mcc, country = EXCLUDED.country, "
    "default_category_id = EXCLUDED.default_category_id, "
    "is_subscription_capable = EXCLUDED.is_subscription_capable "
    "WHERE (merchant.key, merchant.canonical_name, merchant.aliases, merchant.mcc, "
    "merchant.country, merchant.default_category_id, merchant.is_subscription_capable) "
    "IS DISTINCT FROM (EXCLUDED.key, EXCLUDED.canonical_name, EXCLUDED.aliases, EXCLUDED.mcc, "
    "EXCLUDED.country, EXCLUDED.default_category_id, EXCLUDED.is_subscription_capable) "
    "RETURNING (xmax = 0) AS inserted"
).bindparams(
    bindparam("aliases", type_=ARRAY(Text)),
    bindparam("category_id", type_=Uuid),
)
_ARCHIVE_CATEGORY = text(
    "UPDATE category SET archived = true WHERE id = :id AND household_id IS NULL "
    "AND NOT archived RETURNING id"
)
# Rows this loader created are exactly those whose id is reference_id(kind, key). Rows with other
# ids (the Rivera fixture, legacy keys from 0003) belong to someone else and are left alone.
_OWNED_KEYS = {
    "institution": text("SELECT id, key FROM institution"),
    "category": text("SELECT id, key FROM category WHERE household_id IS NULL"),
    "merchant": text("SELECT id, key FROM merchant WHERE key IS NOT NULL"),
}


class Counter:
    def __init__(self) -> None:
        self.inserted = 0
        self.updated = 0

    def add(self, inserted: bool | None) -> None:
        if inserted is None:  # the WHERE clause skipped an unchanged row
            return
        if inserted:
            self.inserted += 1
        else:
            self.updated += 1


class SqlRefdataStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _upsert(self, stmt: object, params: Mapping[str, object]) -> bool | None:
        result = await self._session.execute(stmt, dict(params))  # type: ignore[arg-type]
        return result.scalar_one_or_none()

    async def upsert_currency(self, c: CurrencySeed) -> bool | None:
        return await self._upsert(
            _CURRENCY, {"code": c.code, "name": c.name, "minor_units": c.minor_units}
        )

    async def upsert_institution(self, i: InstitutionSeed) -> bool | None:
        return await self._upsert(
            _INSTITUTION,
            {
                "id": i.id,
                "key": i.key,
                "name": i.name,
                "country": i.country,
                "kind": i.kind,
                "website": i.website,
                "routing": list(i.routing),
                "meta": dict(i.meta),
            },
        )

    async def upsert_category(self, c: CategoryRow) -> bool | None:
        return await self._upsert(
            _CATEGORY,
            {
                "id": c.id,
                "key": c.key,
                "parent_id": c.parent_id,
                "name": c.name,
                "grp": c.grp,
                "tax_hint": c.tax_hint,
            },
        )

    async def upsert_merchant(self, m: MerchantSeed) -> bool | None:
        return await self._upsert(
            _MERCHANT,
            {
                "id": m.id,
                "key": m.key,
                "name": m.name,
                "aliases": list(m.aliases),
                "mcc": m.mcc,
                "country": m.country,
                "category_id": None if m.category is None else reference_id("category", m.category),
                "subscription": m.subscription,
            },
        )

    async def archive_category(self, key: str) -> bool:
        result = await self._session.execute(
            _ARCHIVE_CATEGORY, {"id": reference_id("category", key)}
        )
        return result.scalar_one_or_none() is not None

    async def owned_keys(self, kind: str) -> set[str]:
        """Keys of rows this loader created earlier (id matches the key)."""
        rows = (await self._session.execute(_OWNED_KEYS[kind])).all()
        found: set[str] = set()
        for row in rows:
            row_id: uuid.UUID = row.id
            if row.key is not None and row_id == reference_id(kind, row.key):
                found.add(row.key)
        return found
