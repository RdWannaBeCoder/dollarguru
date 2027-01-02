"""SQL for what people do to the ledger: edits, transfers, rules, review, own categories
(docs/specs/M1.8.md §3.3 to §3.8). RLS scopes every statement to the household."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import CursorResult, bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.types import Integer, Uuid

from dollarguru.contexts.ledger.application.classification import CategoryRow
from dollarguru.contexts.ledger.application.desk import EditRow, LoggedEdit, Transfer
from dollarguru.contexts.ledger.application.review import ReviewTxn
from dollarguru.contexts.ledger.application.rulebook import RuleRowFacts, StoredRule
from dollarguru.contexts.ledger.application.versions import Split, Version
from dollarguru.contexts.ledger.infrastructure.classify_store import (
    ACCOUNTS,
    CATEGORIES,
    SqlClassifyStore,
)
from dollarguru.core.currency import Currency
from dollarguru.core.money import Money
from dollarguru.engines.transfers import AccountFacts

_IDS = bindparam("ids", type_=ARRAY(Uuid()))
_NOW = "LEFT JOIN LATERAL (SELECT * FROM txn_annotation x WHERE x.txn_id = t.id " \
    "ORDER BY x.version DESC LIMIT 1) a ON true "  # fmt: skip
_LINKED = (
    "EXISTS (SELECT 1 FROM transfer_link l WHERE l.status = 'linked' "
    "AND t.id IN (l.out_txn_id, l.in_txn_id))"
)
_SUGGESTED = (
    "EXISTS (SELECT 1 FROM transfer_link l WHERE l.status = 'suggested' "
    "AND t.id IN (l.out_txn_id, l.in_txn_id))"
)
_DAY = "COALESCE(t.posted_on, (t.authorized_at AT TIME ZONE 'UTC')::date) AS day"
_MONEY = "t.amount_minor, t.currency, c.minor_units"

_EDIT_ROWS = text(
    f"SELECT t.id, t.account_id, {_DAY}, {_MONEY}, t.kind::text AS kind, e.merchant_key, "  # noqa: S608  # nosec B608
    "a.version, (SELECT l.id FROM transfer_link l WHERE l.status = 'linked' "
    f"AND t.id IN (l.out_txn_id, l.in_txn_id)) AS link_id, {_SUGGESTED} AS suggested, "
    "t.id IN (SELECT app_linked_out_of_sight(:ids)) AS linked_elsewhere "
    "FROM txn_current t JOIN currency c ON c.code = t.currency "
    f"LEFT JOIN txn_enrichment e ON e.txn_id = t.id {_NOW} "
    "WHERE t.id = ANY (:ids) ORDER BY t.id"
).bindparams(_IDS)
_VERSIONS = text(
    "SELECT a.* FROM txn_annotation a JOIN unnest(:ids, :versions) AS w(txn_id, version) "
    "ON w.txn_id = a.txn_id AND w.version = a.version"
).bindparams(_IDS, bindparam("versions", type_=ARRAY(Integer())))
_VERSION_SPLITS = text(
    "SELECT s.* FROM txn_split s JOIN unnest(:ids, :versions) AS w(txn_id, version) "
    "ON w.txn_id = s.txn_id AND w.version = s.version ORDER BY s.txn_id, s.line"
).bindparams(_IDS, bindparam("versions", type_=ARRAY(Integer())))
_SIMILAR = text(
    "SELECT t.id FROM txn_current t JOIN txn_enrichment e ON e.txn_id = t.id "  # noqa: S608  # nosec B608
    f"AND e.merchant_key = :key {_NOW} "
    "WHERE COALESCE(a.step, 'none') NOT IN ('person', 'transfer') "
    f"AND NOT {_LINKED} ORDER BY t.posted_on DESC NULLS FIRST, t.id LIMIT :limit"
)
_SET_KIND = text(
    "UPDATE txn SET kind = CAST(:kind AS txn_kind), updated_seq = updated_seq + 1 "
    "WHERE id = :id AND kind <> CAST(:kind AS txn_kind)"
)
_ADD_EDIT = text(
    "INSERT INTO ledger_edit (id, household_id, actor, action, detail, undoes, created_at) "
    "VALUES (:id, app_household(), :actor, :action, CAST(:detail AS jsonb), :undoes, :at)"
)
_EDIT_COLUMNS = (
    "SELECT e.id, e.actor, p.display_name, e.action, e.detail, e.undoes, "
    "EXISTS (SELECT 1 FROM ledger_edit u WHERE u.undoes = e.id) AS undone, e.created_at, "
    "app_edit_out_of_sight(e.id) "
    "FROM ledger_edit e LEFT JOIN person p ON e.actor = 'user:' || p.user_id::text "
)
_EDIT = text(_EDIT_COLUMNS + "WHERE e.id = :id")
_EDITS = text(
    _EDIT_COLUMNS + "WHERE CAST(:at AS timestamptz) IS NULL OR e.created_at < :at "
    "OR (e.created_at = :at AND e.id < CAST(:id AS uuid)) "
    "ORDER BY e.created_at DESC, e.id DESC LIMIT :limit"
)
# The version just before the edit's first one on each row that still shows the edit.
_BEFORE_EDIT = text(
    "SELECT t.id, (SELECT max(b.version) FROM txn_annotation b WHERE b.txn_id = t.id "  # noqa: S608  # nosec B608
    "AND b.version < (SELECT min(f.version) FROM txn_annotation f WHERE f.txn_id = t.id "
    f"AND f.edit_id = :id)) AS version FROM txn_current t {_NOW} WHERE a.edit_id = :id "
    "AND t.id IN (SELECT txn_id FROM txn_annotation WHERE edit_id = :id) ORDER BY t.id"
)
_EDITED_ROWS = text("SELECT (detail->>'txns')::int FROM ledger_edit WHERE id = :id")
_TRANSFER = text(
    "SELECT id, out_txn_id, in_txn_id, status, method, fx_rate FROM transfer_link WHERE id = :id"
)
_END_PAIR = text(
    "UPDATE transfer_link SET status = 'broken' "
    "WHERE out_txn_id = :out AND in_txn_id = :in AND status = 'rejected'"
)
_ADD_TRANSFER = text(
    "INSERT INTO transfer_link (id, household_id, out_txn_id, in_txn_id, method, confidence, "
    "status, fx_rate, decided_by, decided_at) VALUES (:id, app_household(), :out, :in, "
    ":method, 1, :status, :rate, :by, :at)"
)
# A decision by a person makes the link theirs, which also protects it from an import undo.
_SET_TRANSFER = text(
    "UPDATE transfer_link SET status = CAST(:status AS text), decided_by = :by, "
    "decided_at = :at, method = CASE WHEN CAST(:status AS text) = 'linked' THEN 'user' "
    "ELSE method END WHERE id = :id"
)
_FORGET = text(
    "DELETE FROM transfer_link WHERE status = 'suggested' "
    "AND (out_txn_id = ANY (:ids) OR in_txn_id = ANY (:ids))"
).bindparams(_IDS)
_CORRECTIONS = text(
    "SELECT s.category_id, count(DISTINCT a.edit_id) FROM txn_current t "  # noqa: S608  # nosec B608
    f"JOIN txn_enrichment e ON e.txn_id = t.id AND e.merchant_key = :key {_NOW} "
    "JOIN txn_split s ON s.txn_id = t.id AND s.version = a.version "
    "JOIN account ac ON ac.id = t.account_id AND CASE WHEN CAST(:person AS uuid) IS NULL "
    "THEN ac.visibility = 'shared' ELSE ac.visibility <> 'shared' AND EXISTS (SELECT 1 "
    "FROM account_ownership o WHERE o.account_id = ac.id AND o.person_id = :person) END "
    "WHERE a.step = 'person' AND a.reason = 'chosen' AND a.edit_id IS NOT NULL "
    "AND (SELECT count(*) FROM txn_split n WHERE n.txn_id = t.id AND n.version = a.version) = 1 "
    "GROUP BY s.category_id ORDER BY s.category_id"
)
_ME = text("SELECT app_person()")
_ELSEWHERE = text("SELECT app_linked_out_of_sight(:ids)").bindparams(_IDS)
_MERCHANT_NAME = text(
    "SELECT COALESCE((SELECT canonical_name FROM merchant WHERE 'sys:' || key = :key), "
    "(SELECT merchant_name FROM txn_enrichment WHERE merchant_key = :key "
    "ORDER BY updated_at DESC, txn_id LIMIT 1))"
)

_RULE = (
    "SELECT id, name, priority, conditions, actions, origin, status, hit_count, last_hit_at, "
    "applies_since, person_id FROM rule "
)
_ALL_RULES = text(_RULE + "WHERE status <> 'dismissed' ORDER BY priority, id")
_ONE_RULE = text(_RULE + "WHERE id = :id")
_MERCHANT_RULES = text(
    _RULE + "WHERE conditions - 'direction' = jsonb_build_object('merchant', CAST(:key AS text)) "
    "ORDER BY priority, id"
)
_ADD_RULE = text(
    "INSERT INTO rule (id, household_id, name, priority, conditions, actions, origin, status, "
    "created_by, person_id, applies_since) VALUES (:id, app_household(), :name, :priority, "
    "CAST(:conditions AS jsonb), CAST(:actions AS jsonb), :origin, :status, :by, "
    ":person, "
    "CASE WHEN :past THEN NULL ELSE now() END)"
)
_UPDATE_RULE = text(
    "UPDATE rule SET name = :name, priority = :priority, conditions = CAST(:conditions AS jsonb), "
    "actions = CAST(:actions AS jsonb), status = :status, updated_at = now(), applies_since = "
    "CASE WHEN CAST(:past AS boolean) IS NULL THEN applies_since WHEN :past THEN NULL "
    "ELSE now() END WHERE id = :id"
)
_ORDER = text(
    "UPDATE rule SET priority = o.n, updated_at = now() "
    "FROM unnest(:ids) WITH ORDINALITY AS o(id, n) WHERE rule.id = o.id"
).bindparams(_IDS)
_DROP_PROPOSALS = text("DELETE FROM rule WHERE id = ANY (:ids) AND status = 'proposed'").bindparams(
    _IDS
)
_RULE_ROWS = text(
    f"SELECT t.id, t.account_id, {_DAY}, {_MONEY}, t.description_raw, e.bank_description, "  # noqa: S608  # nosec B608
    f"e.merchant_key, a.step, {_LINKED} AS linked, a.tags, a.is_excluded, a.business_flag, "
    "ARRAY(SELECT s.category_id FROM txn_split s WHERE s.txn_id = t.id "
    "AND s.version = a.version ORDER BY s.line) AS category_ids "
    "FROM txn_current t JOIN currency c ON c.code = t.currency "
    f"LEFT JOIN txn_enrichment e ON e.txn_id = t.id {_NOW} "
    "ORDER BY t.posted_on DESC NULLS FIRST, t.id"
)
_ACCOUNT_NAMES = text("SELECT id, COALESCE(nickname, name) FROM account")

_REVIEW_COLUMNS = (
    f"SELECT t.id, t.account_id, {_DAY}, {_MONEY}, t.description_raw, e.merchant_key, "  # noqa: S608  # nosec B608
    "e.merchant_name, COALESCE(a.step, 'none') AS step, "
    "(SELECT s.category_id FROM txn_split s WHERE s.txn_id = t.id AND s.version = a.version "
    "ORDER BY abs(s.amount_minor) DESC, s.line LIMIT 1) AS category_id "
    "FROM txn_current t JOIN currency c ON c.code = t.currency "
    f"LEFT JOIN txn_enrichment e ON e.txn_id = t.id {_NOW} "
)
_REVIEW_ROWS = text(
    _REVIEW_COLUMNS + f"WHERE a.needs_review AND NOT {_SUGGESTED} "
    "ORDER BY t.posted_on DESC NULLS FIRST, t.id"
)
_REVIEW_BY_ID = text(_REVIEW_COLUMNS + "WHERE t.id = ANY (:ids)").bindparams(_IDS)
_WAITING_LINKS = text(
    "SELECT l.id, l.out_txn_id, l.in_txn_id FROM transfer_link l "
    "JOIN txn_current o ON o.id = l.out_txn_id JOIN txn_current i ON i.id = l.in_txn_id "
    "WHERE l.status = 'suggested' ORDER BY o.posted_on DESC NULLS FIRST, l.confidence DESC, l.id"
)

_ADD_CATEGORY = text(
    "INSERT INTO category (id, household_id, parent_id, name, grp) "
    "VALUES (:id, app_household(), :parent, :name, CAST(:grp AS category_group))"
)
_UPDATE_CATEGORY = text(
    "UPDATE category SET name = :name, archived = :archived "
    "WHERE id = :id AND household_id = app_household()"
)
_SET_AI_EXCLUDED = text("UPDATE account SET ai_excluded = :excluded WHERE id = :id")
_AI_EXCLUDED = text("SELECT id FROM account WHERE ai_excluded ORDER BY id")


def _object(value: Any) -> dict[str, object]:
    return json.loads(value) if isinstance(value, str) else value


def money(r: Any) -> Money:
    return Money(int(r.amount_minor), Currency(r.currency.strip(), r.minor_units))


def _edit(r: Any) -> LoggedEdit:
    return LoggedEdit(r[0], r[1], r[2], r[3], _object(r[4]), r[5], r[6], r[7], r[8])


def _rule(r: Any) -> StoredRule:
    return StoredRule(
        r[0], r[1], r[2], _object(r[3]), _object(r[4]), r[5], r[6], r[7], r[8], r[9], r[10]
    )


def _review(r: Any) -> ReviewTxn:
    return ReviewTxn(
        txn_id=r.id,
        account_id=r.account_id,
        day=r.day,
        amount=money(r),
        description=r.description_raw,
        merchant_key=r.merchant_key,
        merchant_name=r.merchant_name,
        step=r.step,
        category_id=r.category_id,
    )


class SqlEditStore(SqlClassifyStore):
    """Implements the desk's, the rulebook's, the review queue's and the taxonomy's stores."""

    async def categories(self) -> list[CategoryRow]:
        rows = (await self._s.execute(CATEGORIES)).all()
        return [CategoryRow(r[0], r[1], r[2], r[3], r[4], r[5]) for r in rows]

    async def account_facts(self) -> Mapping[UUID, AccountFacts]:
        return {r[0]: AccountFacts(r[1], r[2]) for r in (await self._s.execute(ACCOUNTS)).all()}

    async def _versions(self, wanted: Mapping[UUID, int]) -> dict[UUID, Version]:
        if not wanted:
            return {}
        params = {"ids": list(wanted), "versions": list(wanted.values())}
        splits: defaultdict[UUID, list[Split]] = defaultdict(list)
        for s in (await self._s.execute(_VERSION_SPLITS, params)).all():
            splits[s.txn_id].append(Split(s.category_id, int(s.amount_minor), s.person_id, s.memo))
        return {
            r.txn_id: Version(
                version=r.version,
                author=r.author,
                step=r.step,
                reason=r.reason,
                needs_review=r.needs_review,
                tags=tuple(r.tags),
                excluded=r.is_excluded,
                business=r.business_flag,
                note=r.note,
                property_id=r.property_id,
                tax_relevance=r.tax_relevance,
                engine_version=r.engine_version,
                inputs_hash=r.inputs_hash,
                edit_id=r.edit_id,
                splits=tuple(splits[r.txn_id]),
            )
            for r in (await self._s.execute(_VERSIONS, params)).all()
        }

    async def edit_rows(self, txn_ids: Sequence[UUID]) -> list[EditRow]:
        if not txn_ids:
            return []
        rows = (await self._s.execute(_EDIT_ROWS, {"ids": list(txn_ids)})).all()
        versions = await self._versions({r.id: r.version for r in rows if r.version is not None})
        return [
            EditRow(
                txn_id=r.id,
                account_id=r.account_id,
                day=r.day,
                amount=money(r),
                kind=r.kind,
                merchant_key=r.merchant_key,
                current=versions.get(r.id),
                link_id=r.link_id,
                suggested=r.suggested,
                linked_elsewhere=r.linked_elsewhere,
            )
            for r in rows
        ]

    async def similar(self, merchant_key: str, *, limit: int) -> list[UUID]:
        params = {"key": merchant_key, "limit": limit}
        return list((await self._s.execute(_SIMILAR, params)).scalars())

    async def set_kinds(self, kinds: Sequence[tuple[UUID, str]]) -> None:
        if kinds:
            await self._s.execute(_SET_KIND, [{"id": i, "kind": k} for i, k in kinds])

    # ---------------------------------------------------------------------- the activity log

    async def add_edit(
        self,
        edit_id: UUID,
        actor: str,
        action: str,
        detail: Mapping[str, object],
        undoes: UUID | None,
        at: datetime,
    ) -> None:
        await self._s.execute(
            _ADD_EDIT,
            {
                "id": edit_id,
                "actor": actor,
                "action": action,
                "detail": json.dumps(detail),
                "undoes": undoes,
                "at": at,
            },
        )

    async def edit(self, edit_id: UUID) -> LoggedEdit | None:
        r = (await self._s.execute(_EDIT, {"id": edit_id})).first()
        return _edit(r) if r is not None else None

    async def edits(self, before: tuple[datetime, UUID] | None, limit: int) -> list[LoggedEdit]:
        at, ident = before or (None, None)
        params = {"at": at, "id": ident, "limit": limit}
        return [_edit(r) for r in (await self._s.execute(_EDITS, params)).all()]

    async def before_edit(self, edit_id: UUID) -> list[tuple[UUID, Version | None]]:
        rows = (await self._s.execute(_BEFORE_EDIT, {"id": edit_id})).all()
        versions = await self._versions({r[0]: r[1] for r in rows if r[1] is not None})
        return [(r[0], versions.get(r[0])) for r in rows]

    async def edited_rows(self, edit_id: UUID) -> int:
        return int((await self._s.execute(_EDITED_ROWS, {"id": edit_id})).scalar() or 0)

    # --------------------------------------------------------------------------- transfers

    async def transfer(self, link_id: UUID) -> Transfer | None:
        r = (await self._s.execute(_TRANSFER, {"id": link_id})).first()
        return Transfer(r[0], r[1], r[2], r[3], r[4], r[5]) if r is not None else None

    async def add_transfer(self, link: Transfer, actor: str, at: datetime) -> None:
        # Linking a pair someone had rejected replaces that decision.
        pair = {"out": link.out_id, "in": link.in_id}
        await self._s.execute(_END_PAIR, pair)
        await self._s.execute(
            _ADD_TRANSFER,
            {
                **pair,
                "id": link.link_id,
                "method": link.method,
                "status": link.status,
                "rate": link.fx_rate,
                "by": actor,
                "at": at,
            },
        )

    async def set_transfer(self, link_id: UUID, status: str, actor: str, at: datetime) -> None:
        params = {"id": link_id, "status": status, "by": actor, "at": at}
        await self._s.execute(_SET_TRANSFER, params)

    async def forget_suggestions(self, txn_ids: Sequence[UUID]) -> None:
        await self._s.execute(_FORGET, {"ids": list(txn_ids)})

    async def me(self) -> UUID | None:
        return (await self._s.execute(_ME)).scalar_one()

    async def linked_elsewhere(self, txn_ids: Sequence[UUID]) -> set[UUID]:
        return set((await self._s.execute(_ELSEWHERE, {"ids": list(txn_ids)})).scalars())

    async def corrections(
        self, merchant_key: str, person_id: UUID | None
    ) -> list[tuple[UUID, int]]:
        params = {"key": merchant_key, "person": person_id}
        rows = (await self._s.execute(_CORRECTIONS, params)).all()
        return [(r[0], int(r[1])) for r in rows]

    async def merchant_name(self, merchant_key: str) -> str | None:
        return (await self._s.execute(_MERCHANT_NAME, {"key": merchant_key})).scalar()

    # ------------------------------------------------------------------------------- rules

    async def rules(self) -> list[StoredRule]:
        return [_rule(r) for r in (await self._s.execute(_ALL_RULES)).all()]

    async def rule(self, rule_id: UUID) -> StoredRule | None:
        r = (await self._s.execute(_ONE_RULE, {"id": rule_id})).first()
        return _rule(r) if r is not None else None

    async def merchant_rules(self, merchant_key: str) -> list[StoredRule]:
        rows = (await self._s.execute(_MERCHANT_RULES, {"key": merchant_key})).all()
        return [_rule(r) for r in rows]

    async def add_rule(self, rule: StoredRule, actor: str, *, past: bool) -> None:
        await self._s.execute(
            _ADD_RULE,
            {
                "id": rule.rule_id,
                "name": rule.name,
                "priority": rule.priority,
                "conditions": json.dumps(rule.conditions),
                "actions": json.dumps(rule.actions),
                "origin": rule.origin,
                "status": rule.status,
                "by": actor,
                "person": rule.person_id,
                "past": past,
            },
        )

    async def update_rule(self, rule: StoredRule, *, past: bool | None) -> None:
        await self._s.execute(
            _UPDATE_RULE,
            {
                "id": rule.rule_id,
                "name": rule.name,
                "priority": rule.priority,
                "conditions": json.dumps(rule.conditions),
                "actions": json.dumps(rule.actions),
                "status": rule.status,
                "past": past,
            },
        )

    async def set_order(self, rule_ids: Sequence[UUID]) -> None:
        if rule_ids:
            await self._s.execute(_ORDER, {"ids": list(rule_ids)})

    async def drop_proposals(self, rule_ids: Sequence[UUID]) -> None:
        if rule_ids:
            await self._s.execute(_DROP_PROPOSALS, {"ids": list(rule_ids)})

    async def rule_rows(self) -> list[RuleRowFacts]:
        return [
            RuleRowFacts(
                txn_id=r.id,
                account_id=r.account_id,
                day=r.day,
                amount=money(r),
                description=r.description_raw,
                bank_description=r.bank_description,
                merchant_key=r.merchant_key,
                step=r.step,
                linked=r.linked,
                category_ids=tuple(r.category_ids),
                tags=tuple(r.tags or ()),
                excluded=bool(r.is_excluded),
                business=bool(r.business_flag),
            )
            for r in (await self._s.execute(_RULE_ROWS)).all()
        ]

    async def account_names(self) -> Mapping[UUID, str]:
        return {r[0]: r[1] for r in (await self._s.execute(_ACCOUNT_NAMES)).all()}

    # ------------------------------------------------------------------------------ review

    async def review_rows(self) -> list[ReviewTxn]:
        return [_review(r) for r in (await self._s.execute(_REVIEW_ROWS)).all()]

    async def review_transfers(self) -> list[tuple[UUID, ReviewTxn, ReviewTxn]]:
        links = (await self._s.execute(_WAITING_LINKS)).all()
        ids = {i for r in links for i in (r[1], r[2])}
        if not ids:
            return []
        found = (await self._s.execute(_REVIEW_BY_ID, {"ids": list(ids)})).all()
        rows = {r.id: _review(r) for r in found}
        return [(r[0], rows[r[1]], rows[r[2]]) for r in links]

    # ------------------------------------------------------------- own categories, accounts

    async def add_category(self, category: CategoryRow) -> None:
        await self._s.execute(
            _ADD_CATEGORY,
            {
                "id": category.category_id,
                "parent": category.parent_id,
                "name": category.name,
                "grp": category.group,
            },
        )

    async def update_category(self, category: CategoryRow) -> None:
        await self._s.execute(
            _UPDATE_CATEGORY,
            {"id": category.category_id, "name": category.name, "archived": category.archived},
        )

    async def ai_excluded(self) -> list[UUID]:
        return list((await self._s.execute(_AI_EXCLUDED)).scalars())

    async def set_ai_excluded(self, account_id: UUID, *, excluded: bool) -> bool:
        params = {"id": account_id, "excluded": excluded}
        result = cast(CursorResult[Any], await self._s.execute(_SET_AI_EXCLUDED, params))
        return result.rowcount == 1
