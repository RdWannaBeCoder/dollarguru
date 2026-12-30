"""SQL behind transaction search, detail and history (docs/specs/M1.8.md §4).

The filter is assembled from constant fragments; every value is a bound parameter.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.types import Uuid

from dollarguru.contexts.ledger.application.desk import Categories
from dollarguru.contexts.ledger.application.rulebook import summary_of
from dollarguru.contexts.ledger.application.search import (
    CategoryRef,
    Cursor,
    Filter,
    FoundTxn,
    MerchantHit,
    PastVersion,
    SplitView,
)
from dollarguru.contexts.ledger.infrastructure.edit_store import SqlEditStore, money
from dollarguru.core.currency import Currency
from dollarguru.core.money import Money

_FROM = (
    " FROM txn_current t JOIN currency c ON c.code = t.currency "
    "JOIN account ac ON ac.id = t.account_id "
    "LEFT JOIN txn_enrichment e ON e.txn_id = t.id "
    "LEFT JOIN LATERAL (SELECT * FROM txn_annotation x WHERE x.txn_id = t.id "
    "ORDER BY x.version DESC LIMIT 1) a ON true "
)
_COLUMNS = (
    "SELECT t.id, t.account_id, COALESCE(ac.nickname, ac.name) AS account_name, t.posted_on, "  # noqa: S608  # nosec B608
    "t.authorized_at, t.amount_minor, t.currency, c.minor_units, t.description_raw, "
    "e.merchant_key, e.merchant_name, t.kind::text AS kind, t.source::text AS source, "
    "a.version, a.step, a.reason, a.needs_review, a.tags, a.is_excluded, a.business_flag, "
    "a.note, (SELECT count(*) FROM txn_split s WHERE s.txn_id = t.id AND s.version = a.version) "
    "AS splits, (SELECT l.id FROM transfer_link l WHERE l.status = 'linked' "
    "AND t.id IN (l.out_txn_id, l.in_txn_id)) AS transfer_id, "
    "(SELECT ARRAY[g.id::text, CASE WHEN g.household_id IS NULL THEN g.key END, g.name, "
    "g.grp::text] FROM txn_split s JOIN category g ON g.id = s.category_id "
    "WHERE s.txn_id = t.id AND s.version = a.version "
    "ORDER BY abs(s.amount_minor) DESC, s.line LIMIT 1) AS category" + _FROM
)
_ORDER = " ORDER BY t.posted_on DESC NULLS FIRST, t.id LIMIT :limit"
_IDS = bindparam("ids", type_=ARRAY(Uuid()))
_FOUND = text(_COLUMNS + "WHERE t.id = ANY (:ids)").bindparams(_IDS)
_SPLITS = text(
    "SELECT g.id, CASE WHEN g.household_id IS NULL THEN g.key END, g.name, g.grp::text, "
    "s.amount_minor, t.currency, c.minor_units, s.memo FROM txn_split s "
    "JOIN category g ON g.id = s.category_id JOIN txn t ON t.id = s.txn_id "
    "JOIN currency c ON c.code = t.currency "
    "WHERE s.txn_id = :id AND s.version = :version ORDER BY s.line"
)
_LINKS_OF = text(
    "SELECT id, status, CASE WHEN out_txn_id = :id THEN in_txn_id ELSE out_txn_id END, fx_rate, "
    "method = 'user' FROM transfer_link WHERE status IN ('linked', 'suggested') "
    "AND (out_txn_id = :id OR in_txn_id = :id) ORDER BY status, confidence DESC, id"
)
_VERSIONS_OF = text(
    "SELECT a.version, a.created_at, a.author, p.display_name, a.step, a.reason, a.needs_review, "
    "a.tags, a.is_excluded, a.business_flag, a.note, a.edit_id, "
    "ARRAY(SELECT s.category_id FROM txn_split s WHERE s.txn_id = a.txn_id "
    "AND s.version = a.version ORDER BY abs(s.amount_minor) DESC, s.line) AS category_ids "
    "FROM txn_annotation a JOIN txn_current t ON t.id = a.txn_id "
    "LEFT JOIN person p ON a.author = 'user:' || p.user_id::text "
    "WHERE a.txn_id = :id ORDER BY a.version DESC"
)
# Your own history first (most used), then the system list, for a manual entry's autocomplete.
_MERCHANTS = text(
    "WITH mine AS (SELECT e.merchant_key AS key, max(e.merchant_name) AS name, count(*) AS n, "
    "mode() WITHIN GROUP (ORDER BY s.category_id) AS category_id FROM txn_enrichment e "
    "JOIN txn_current t ON t.id = e.txn_id LEFT JOIN LATERAL (SELECT z.category_id "
    "FROM txn_split z WHERE z.txn_id = t.id AND t.amount_minor < 0 "
    "ORDER BY z.version DESC, z.line LIMIT 1) s ON true "
    "WHERE e.merchant_name ILIKE :like GROUP BY e.merchant_key), "
    "every AS (SELECT * FROM mine UNION ALL SELECT 'sys:' || m.key, m.canonical_name, 0, "
    "m.default_category_id FROM merchant m WHERE m.key IS NOT NULL "
    "AND m.canonical_name ILIKE :like AND 'sys:' || m.key NOT IN (SELECT key FROM mine)) "
    "SELECT key, name, n, category_id FROM every ORDER BY n DESC, name, key LIMIT :limit"
)

_VIEWS = {
    "all": "",
    "review": "a.needs_review",
    "income": "t.kind = 'income'",
    "transfers": "(t.kind = 'transfer' OR EXISTS (SELECT 1 FROM transfer_link l "
    "WHERE l.status IN ('linked', 'suggested') AND t.id IN (l.out_txn_id, l.in_txn_id)))",
}


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class _Where:
    """Constant fragments and the values bound to them."""

    def __init__(self) -> None:
        self.fragments: list[str] = []
        self.params: dict[str, object] = {}

    def add(self, fragment: str, **values: object) -> None:
        self.fragments.append(fragment)
        self.params.update(values)


# A filter's field, the parameter it binds, and what it compares; None and () filter nothing.
_SIZE = "* power(10::numeric, c.minor_units)"
_SIMPLE: tuple[tuple[str, str, str], ...] = (
    ("first_day", "first", "(t.posted_on IS NULL OR t.posted_on >= :first)"),
    ("last_day", "last", "t.posted_on <= :last"),
    ("amount_min", "low", f"abs(t.amount_minor) >= :low {_SIZE}"),
    ("amount_max", "high", f"abs(t.amount_minor) <= :high {_SIZE}"),
    ("tag", "tag", "CAST(:tag AS text) = ANY (a.tags)"),
    ("merchant_key", "merchant", "e.merchant_key = :merchant"),
    ("account_ids", "accounts", "t.account_id = ANY (:accounts)"),
    (
        "category_ids",
        "categories",
        "EXISTS (SELECT 1 FROM txn_split s WHERE s.txn_id = t.id AND s.version = a.version "
        "AND s.category_id IN (SELECT id FROM category WHERE id = ANY (:categories) "
        "OR parent_id = ANY (:categories)))",
    ),
)


def _add_words(where: _Where, flt: Filter) -> None:
    words = (flt.text or "").strip()
    if not words:
        return
    wanted = "t.description_raw ILIKE :like OR e.merchant_name ILIKE :like OR a.note ILIKE :like"
    where.params["like"] = _like(words)
    amount = flt.text_amount
    if amount is None:
        where.add(f"({wanted})")
    else:
        where.add(f"({wanted} OR abs(t.amount_minor) = :exact {_SIZE})", exact=amount)


def _conditions(flt: Filter, before: Cursor | None) -> _Where:
    where = _Where()
    _add_words(where, flt)
    for name, param, fragment in _SIMPLE:
        value = getattr(flt, name)
        if value is not None and value != ():
            where.add(fragment, **{param: list(value) if isinstance(value, tuple) else value})  # pyright: ignore[reportUnknownArgumentType]
    if flt.direction is not None:
        where.add("t.amount_minor > 0" if flt.direction == "in" else "t.amount_minor < 0")
    if _VIEWS[flt.view]:
        where.add(_VIEWS[flt.view])
    if before is not None and before.day is None:
        where.add("(t.posted_on IS NOT NULL OR t.id > :after)", after=before.txn_id)
    elif before is not None:
        where.add(
            "(t.posted_on < :day OR (t.posted_on = :day AND t.id > :after))",
            day=before.day,
            after=before.txn_id,
        )
    return where


def _found(r: Any) -> FoundTxn:
    category = None
    if r.category is not None:
        ident, key, name, group = r.category
        category = CategoryRef(UUID(ident), key, name, group)
    return FoundTxn(
        txn_id=r.id,
        account_id=r.account_id,
        account_name=r.account_name,
        posted_on=r.posted_on,
        authorized_at=r.authorized_at,
        amount=money(r),
        description=r.description_raw,
        merchant_key=r.merchant_key,
        merchant_name=r.merchant_name,
        kind=r.kind,
        source=r.source,
        version=r.version or 0,
        step=r.step,
        reason=r.reason,
        needs_review=bool(r.needs_review),
        category=category,
        splits=int(r.splits),
        tags=tuple(r.tags or ()),
        excluded=bool(r.is_excluded),
        business=bool(r.business_flag),
        note=r.note,
        transfer_id=r.transfer_id,
    )


class SqlSearchStore(SqlEditStore):
    async def search(self, flt: Filter, before: Cursor | None, limit: int) -> list[FoundTxn]:
        where = _conditions(flt, before)
        fragments = " AND ".join(where.fragments)
        sql = _COLUMNS + (f"WHERE {fragments}" if fragments else "") + _ORDER
        arrays = [
            bindparam(k, type_=ARRAY(Uuid()))
            for k in ("accounts", "categories")
            if k in where.params
        ]
        statement = text(sql).bindparams(*arrays)
        rows = (await self._s.execute(statement, {**where.params, "limit": limit})).all()
        return [_found(r) for r in rows]

    async def found(self, txn_ids: Sequence[UUID]) -> list[FoundTxn]:
        if not txn_ids:
            return []
        return [_found(r) for r in (await self._s.execute(_FOUND, {"ids": list(txn_ids)})).all()]

    async def split_views(self, txn_id: UUID, version: int) -> list[SplitView]:
        rows = (await self._s.execute(_SPLITS, {"id": txn_id, "version": version})).all()
        return [
            SplitView(
                CategoryRef(r[0], r[1], r[2], r[3]),
                Money(int(r[4]), Currency(r[5].strip(), r[6])),
                r[7],
            )
            for r in rows
        ]

    async def links_of(self, txn_id: UUID) -> list[tuple[UUID, str, UUID, Decimal | None, bool]]:
        rows = (await self._s.execute(_LINKS_OF, {"id": txn_id})).all()
        return [(r[0], r[1], r[2], r[3], r[4]) for r in rows]

    async def versions_of(self, txn_id: UUID) -> list[PastVersion]:
        categories = await self.categories()
        refs = {
            c.category_id: CategoryRef(c.category_id, c.key, c.name, c.group) for c in categories
        }
        rows = (await self._s.execute(_VERSIONS_OF, {"id": txn_id})).all()
        return [
            PastVersion(
                version=r.version,
                at=r.created_at,
                author=r.author,
                author_name=r.display_name,
                step=r.step,
                reason=r.reason,
                needs_review=r.needs_review,
                categories=tuple(refs[c] for c in r.category_ids),
                tags=tuple(r.tags),
                excluded=r.is_excluded,
                business=r.business_flag,
                note=r.note,
                edit_id=r.edit_id,
            )
            for r in rows
        ]

    async def merchants(self, wanted: str, limit: int) -> list[MerchantHit]:
        params = {"like": _like(wanted), "limit": limit}
        rows = (await self._s.execute(_MERCHANTS, params)).all()
        return [MerchantHit(r[0], r[1], int(r[2]), r[3]) for r in rows]

    async def rule_summaries(self, rule_ids: Sequence[UUID]) -> Mapping[UUID, str]:
        out: dict[UUID, str] = {}
        if rule_ids:
            categories, accounts = await Categories.load(self), await self.account_names()
            for rule_id in rule_ids:
                rule = await self.rule(rule_id)
                if rule is not None:
                    out[rule_id] = await summary_of(self, rule, categories, accounts)
        return out
