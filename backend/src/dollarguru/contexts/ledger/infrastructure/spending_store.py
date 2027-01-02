"""SQL behind the spending service (docs/specs/M1.9.md §3.1, §3.2). RLS scopes every statement."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import Text, Uuid

from dollarguru.contexts.ledger.application.classification import CategoryRow
from dollarguru.contexts.ledger.application.spending import SpendingRow, Wanted
from dollarguru.contexts.ledger.infrastructure.classify_store import CATEGORIES
from dollarguru.core.clock import HOUSEHOLD_TZ_DEFAULT
from dollarguru.core.currency import Currency
from dollarguru.core.money import Money

_BASE = text(
    "SELECT c.code, c.minor_units FROM household h JOIN currency c ON c.code = h.base_currency "
    "WHERE h.id = app_household()"  # a member of several households can see each of them
)
_FIRST = text(
    "SELECT min(t.posted_on) FROM txn_current t "
    "JOIN account ac ON ac.id = t.account_id AND ac.visibility = 'shared'"
)
# A row the classifier hasn't reached yet has no split: it is one unsorted split until then.
_ROWS = text(
    "SELECT t.id, COALESCE(s.line, 1) AS line_no, d.day, "
    "COALESCE(s.amount_minor, t.amount_minor) AS amount_minor, t.currency, c.minor_units, "
    "g.id AS category_id, CASE WHEN g.household_id IS NULL THEN g.key END AS category_key, "
    "g.grp::text AS grp, t.posted_on IS NULL AS pending, "
    "COALESCE(a.business_flag, false) OR a.property_id IS NOT NULL AS business, "
    "t.account_id, e.merchant_key, a.tags "
    "FROM txn_current t JOIN account ac ON ac.id = t.account_id AND ac.visibility = 'shared' "
    "JOIN currency c ON c.code = t.currency "
    "CROSS JOIN LATERAL (SELECT COALESCE(t.posted_on, (COALESCE(t.authorized_at, t.observed_at) "
    "AT TIME ZONE :zone)::date) AS day) d "
    "LEFT JOIN LATERAL (SELECT * FROM txn_annotation x WHERE x.txn_id = t.id "
    "ORDER BY x.version DESC LIMIT 1) a ON true "
    "LEFT JOIN txn_split s ON s.txn_id = t.id AND s.version = a.version "
    "LEFT JOIN txn_enrichment e ON e.txn_id = t.id "
    "JOIN category g ON g.id = COALESCE(s.category_id, (SELECT u.id FROM category u "
    "WHERE u.household_id IS NULL AND u.key = 'uncategorized')) "
    "WHERE NOT COALESCE(a.is_excluded, false) AND g.grp NOT IN ('income', 'transfer') "
    "AND ((t.posted_on IS NULL OR t.posted_on >= :first) OR a.tags && :tags OR t.id = ANY (:ids)) "
    "ORDER BY d.day, t.id, line_no"
).bindparams(bindparam("tags", type_=ARRAY(Text())), bindparam("ids", type_=ARRAY(Uuid())))
_NOW = text(
    "WITH RECURSIVE chain AS (SELECT id AS asked, id, superseded_by FROM txn "
    "WHERE id = ANY (:ids) UNION SELECT c.asked, t.id, t.superseded_by FROM chain c "
    "JOIN txn t ON t.id = c.superseded_by) "
    "SELECT asked, id FROM chain WHERE superseded_by IS NULL"
).bindparams(bindparam("ids", type_=ARRAY(Uuid())))
_SHARED = text("SELECT id FROM account WHERE visibility = 'shared'")
_IS_SHARED = text(
    "SELECT EXISTS (SELECT 1 FROM txn t JOIN account a ON a.id = t.account_id "
    "WHERE t.id = :id AND a.visibility = 'shared')"
)
_NAMES = text("SELECT id, COALESCE(nickname, name) FROM account")


class SqlSpendingStore:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def base_currency(self) -> Currency:
        code, units = (await self._s.execute(_BASE)).one()
        return Currency(code, units)

    async def history_from(self) -> date | None:
        return (await self._s.execute(_FIRST)).scalar_one()

    async def spending_rows(self, wanted: Wanted) -> list[SpendingRow]:
        found = await self._s.execute(
            _ROWS,
            {
                "zone": HOUSEHOLD_TZ_DEFAULT.key,
                "first": wanted.first_day or date.max,
                "tags": sorted(wanted.tags),
                "ids": sorted(wanted.txn_ids),
            },
        )
        return [
            SpendingRow(
                txn_id=r.id,
                line_no=r.line_no,
                day=r.day,
                amount=Money(r.amount_minor, Currency(r.currency, r.minor_units)),
                category_id=r.category_id,
                category_key=r.category_key,
                group=r.grp,
                pending=r.pending,
                business=r.business,
                account_id=r.account_id,
                merchant_key=r.merchant_key,
                tags=frozenset(r.tags or ()),
            )
            for r in found.all()
        ]

    async def categories(self) -> list[CategoryRow]:
        rows = (await self._s.execute(CATEGORIES)).all()
        return [CategoryRow(*r) for r in rows]

    async def account_names(self) -> Mapping[UUID, str]:
        return {r[0]: r[1] for r in (await self._s.execute(_NAMES)).all()}

    async def shared_accounts(self) -> set[UUID]:
        return set((await self._s.execute(_SHARED)).scalars())

    async def is_shared(self, txn_id: UUID) -> bool:
        return bool((await self._s.execute(_IS_SHARED, {"id": txn_id})).scalar_one())

    async def current_ids(self, txn_ids: Sequence[UUID]) -> Mapping[UUID, UUID]:
        if not txn_ids:
            return {}
        rows = (await self._s.execute(_NOW, {"ids": list(txn_ids)})).all()
        return {r[0]: r[1] for r in rows}
