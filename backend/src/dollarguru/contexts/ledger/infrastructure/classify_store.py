"""SQL for categorization (docs/specs/M1.8.md §3), on one household-scoped dg_app session.

Like the ledger store, every statement relies on RLS for the household.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.types import Date, Uuid

from dollarguru.contexts.ledger.application.classification import (
    BrokenLink,
    CategoryRow,
    Closed,
    CurrentVersion,
    LedgerRow,
    LinkRow,
    MerchantUpdate,
    Reference,
    RowUpdate,
    RuleRow,
    Span,
    Suggestions,
)
from dollarguru.contexts.ledger.infrastructure.versions_store import SqlVersionStore
from dollarguru.core.currency import Currency
from dollarguru.core.money import Money
from dollarguru.engines.ai_questions import Question
from dollarguru.engines.categorize import ENGINE_VERSION as CATEGORIZE_VERSION
from dollarguru.engines.merchant_names import SystemMerchant
from dollarguru.engines.transfers import ENGINE_VERSION as TRANSFERS_VERSION
from dollarguru.engines.transfers import AccountFacts, Pair

CATEGORIES = text(
    "SELECT id, CASE WHEN household_id IS NULL THEN key END, grp::text, name, archived, "
    "parent_id FROM category"
)
_MERCHANTS = text(
    "SELECT m.id, m.key, m.canonical_name, m.aliases, c.key FROM merchant m "
    "LEFT JOIN category c ON c.id = m.default_category_id AND c.household_id IS NULL "
    "WHERE m.key IS NOT NULL"
)
_RULES = text(
    "SELECT id, conditions, actions, applies_since, person_id FROM rule WHERE status = 'active' "
    "ORDER BY priority, id"
)
_CLOSED = text(
    "SELECT a.id, array_remove(array_agg(p.id), NULL) FROM account a "
    "LEFT JOIN account_ownership o ON o.account_id = a.id "
    "LEFT JOIN person p ON p.id = o.person_id AND p.user_id IS NOT NULL "
    "WHERE a.visibility <> 'shared' GROUP BY a.id"
)
ACCOUNTS = text("SELECT id, kind::text, registered_plan::text FROM account")
# Claude may be asked about an account when nobody opted it out and every owner with a login
# agreed, each for themselves. An account without such an owner needs everyone with a login.
_AI_ACCOUNTS = text(
    "WITH agreed AS (SELECT person_id FROM consent WHERE kind = 'llm_categorization' "
    "AND revoked_at IS NULL AND person_id IS NOT NULL), "
    "login AS (SELECT id FROM person WHERE user_id IS NOT NULL AND left_at IS NULL) "
    "SELECT a.id FROM account a WHERE NOT a.ai_excluded AND EXISTS (SELECT 1 FROM login) "
    # Someone who left agrees to nothing, so accounts that are theirs alone are never asked about.
    "AND (EXISTS (SELECT 1 FROM account_ownership o JOIN login l ON l.id = o.person_id "
    "WHERE o.account_id = a.id) OR NOT EXISTS (SELECT 1 FROM account_ownership o "
    "JOIN person g ON g.id = o.person_id WHERE o.account_id = a.id AND g.left_at IS NOT NULL)) "
    "AND NOT EXISTS (SELECT 1 FROM login p "
    "WHERE NOT EXISTS (SELECT 1 FROM agreed g WHERE g.person_id = p.id) "
    "AND (EXISTS (SELECT 1 FROM account_ownership o "
    "WHERE o.account_id = a.id AND o.person_id = p.id) "
    "OR NOT EXISTS (SELECT 1 FROM account_ownership o JOIN login l ON l.id = o.person_id "
    "WHERE o.account_id = a.id)))"
)
_NAMES = text("SELECT display_name FROM person ORDER BY id")
_ANSWERS = text(
    "SELECT DISTINCT ON (descriptor, direction, account_kind) descriptor, direction, "
    "account_kind::text, category_id FROM category_suggestion "
    "ORDER BY descriptor, direction, account_kind, created_at DESC, id"
)
_ADD_ANSWER = text(
    "INSERT INTO category_suggestion (id, household_id, descriptor, direction, account_kind, "
    "model, taxonomy_version, category_id, llm_usage_id) VALUES (:id, app_household(), "
    ":descriptor, :direction, CAST(:kind AS account_kind), :model, :taxonomy, "
    "CAST(:category AS uuid), :usage) ON CONFLICT DO NOTHING"
)
# A link holds while both sides are current rows of different accounts and, in one currency,
# exactly opposite (INV-02). Two currencies can only be linked by hand; those keep.
_BREAK = text(
    "WITH bad AS (SELECT l.id, l.status, l.out_txn_id, l.in_txn_id FROM transfer_link l "
    "LEFT JOIN txn_current o ON o.id = l.out_txn_id LEFT JOIN txn_current i ON i.id = l.in_txn_id "
    "WHERE l.status IN ('linked', 'suggested') AND (o.id IS NULL OR i.id IS NULL "
    "OR o.account_id = i.account_id OR o.amount_minor >= 0 OR i.amount_minor <= 0 "
    "OR (o.currency = i.currency AND o.amount_minor <> -i.amount_minor))), "
    "ended AS (UPDATE transfer_link SET status = 'broken' "
    "WHERE id IN (SELECT id FROM bad WHERE status = 'linked')), "
    "gone AS (DELETE FROM transfer_link "
    "WHERE id IN (SELECT id FROM bad WHERE status = 'suggested')) "
    "SELECT DISTINCT t.id, COALESCE(t.posted_on, (t.authorized_at AT TIME ZONE 'UTC')::date) "
    "FROM bad JOIN txn_current t ON t.id IN (bad.out_txn_id, bad.in_txn_id) ORDER BY t.id"
)
_ROWS = text(
    "SELECT t.id, t.account_id, t.amount_minor, t.currency, c.minor_units, t.posted_on, "
    "COALESCE(t.posted_on, (t.authorized_at AT TIME ZONE 'UTC')::date) AS day, "
    "t.description_raw, t.source::text AS source, t.kind::text AS kind, t.merchant_id, "
    "e.bank_description, e.provider_merchant, e.provider_category, e.provider_confidence, "
    "a.version, a.step, a.reason, a.needs_review, a.tags, a.is_excluded, a.business_flag, "
    "a.note, t.created_at AS arrived_at, s.category_ids, s.total "
    "FROM txn_current t JOIN currency c ON c.code = t.currency "
    "LEFT JOIN txn_enrichment e ON e.txn_id = t.id "
    "LEFT JOIN LATERAL (SELECT * FROM txn_annotation x WHERE x.txn_id = t.id "
    "ORDER BY x.version DESC LIMIT 1) a ON true "
    "LEFT JOIN LATERAL (SELECT array_agg(category_id ORDER BY line) AS category_ids, "
    "sum(amount_minor) AS total FROM txn_split x WHERE x.txn_id = t.id "
    "AND x.version = a.version) s ON true "
    "WHERE COALESCE(t.posted_on, (t.authorized_at AT TIME ZONE 'UTC')::date) IS NULL "
    "OR EXISTS (SELECT 1 FROM unnest(:starts, :ends) AS span(a, b) "
    "WHERE COALESCE(t.posted_on, (t.authorized_at AT TIME ZONE 'UTC')::date) "
    "BETWEEN span.a AND span.b) ORDER BY t.id"
).bindparams(bindparam("starts", type_=ARRAY(Date())), bindparam("ends", type_=ARRAY(Date())))
_LINKS = text(
    "SELECT out_txn_id, in_txn_id, status FROM transfer_link WHERE status <> 'broken' "
    "AND (out_txn_id = ANY (:ids) OR in_txn_id = ANY (:ids)) ORDER BY out_txn_id, in_txn_id"
).bindparams(bindparam("ids", type_=ARRAY(Uuid())))
_ADD_LINK = text(
    "INSERT INTO transfer_link (id, household_id, out_txn_id, in_txn_id, method, confidence, "
    "status, engine_version) VALUES (:id, app_household(), :out, :in, 'heuristic', :score, "
    ":status, :engine) ON CONFLICT (out_txn_id, in_txn_id) WHERE status <> 'broken' "
    "DO UPDATE SET status = EXCLUDED.status, confidence = EXCLUDED.confidence, "
    "engine_version = EXCLUDED.engine_version WHERE transfer_link.status = 'suggested'"
)
_DROP_SUGGESTION = text(
    "DELETE FROM transfer_link WHERE out_txn_id = :out AND in_txn_id = :in AND status = 'suggested'"
)
_MERCHANT = text(
    "INSERT INTO txn_enrichment (txn_id, household_id, merchant_key, merchant_name, "
    "engine_version) VALUES (:id, app_household(), CAST(:key AS text), CAST(:name AS text), "
    ":engine) ON CONFLICT (txn_id) DO UPDATE SET merchant_key = EXCLUDED.merchant_key, "
    "merchant_name = EXCLUDED.merchant_name, engine_version = EXCLUDED.engine_version, "
    "updated_at = now() WHERE (txn_enrichment.merchant_key, txn_enrichment.merchant_name, "
    "txn_enrichment.engine_version) IS DISTINCT FROM "
    "(EXCLUDED.merchant_key, EXCLUDED.merchant_name, EXCLUDED.engine_version)"
)
_UPDATE_ROW = text(
    "UPDATE txn SET kind = CAST(:kind AS txn_kind), merchant_id = :merchant, "
    "updated_seq = updated_seq + 1 WHERE id = :id"
)
_RULE_HITS = text("UPDATE rule SET hit_count = hit_count + :n, last_hit_at = :at WHERE id = :id")
_STEP_COUNTS = text(
    "SELECT COALESCE(a.step, 'waiting'), count(*) FROM txn_current t LEFT JOIN LATERAL "
    "(SELECT step FROM txn_annotation x WHERE x.txn_id = t.id ORDER BY x.version DESC LIMIT 1) a "
    "ON true GROUP BY 1"
)
_REVIEW_COUNT = text(
    "SELECT count(*) FROM txn_current t JOIN LATERAL (SELECT needs_review FROM txn_annotation x "
    "WHERE x.txn_id = t.id ORDER BY x.version DESC LIMIT 1) a ON a.needs_review"
)
_UNDECIDED = text(
    "SELECT COALESCE(a.reason, 'unknown'), count(*) FROM txn_current t JOIN LATERAL "
    "(SELECT step, reason FROM txn_annotation x WHERE x.txn_id = t.id "
    "ORDER BY x.version DESC LIMIT 1) a ON a.step = 'none' GROUP BY 1"
)
# An upper bound: names of household members are only checked before a request is made.
_ASKABLE = text(
    "SELECT count(*), count(DISTINCT e.merchant_key) FROM txn_current t "
    "JOIN txn_enrichment e ON e.txn_id = t.id AND e.merchant_key IS NOT NULL "
    "AND COALESCE(e.provider_category, '') NOT LIKE 'TRANSFER\\_%' "
    "AND COALESCE(e.provider_category, '') NOT LIKE 'INCOME%' "
    "JOIN LATERAL (SELECT step, reason FROM txn_annotation x WHERE x.txn_id = t.id "
    "ORDER BY x.version DESC LIMIT 1) a ON a.step = 'none' AND a.reason = 'no_match'"
)
_LINK_COUNTS = text("SELECT status, count(*) FROM transfer_link GROUP BY status")
_PROVIDER_CODES = text(
    "SELECT e.provider_category, e.provider_confidence, count(*) FROM txn_enrichment e "
    "JOIN txn_current t ON t.id = e.txn_id WHERE e.provider_category IS NOT NULL GROUP BY 1, 2"
)


def _object(value: Any) -> Mapping[str, object]:
    return json.loads(value) if isinstance(value, str) else value


def _row(r: Any) -> LedgerRow:
    current = None
    if r.version is not None:
        current = CurrentVersion(
            version=r.version,
            step=r.step,
            reason=r.reason,
            needs_review=r.needs_review,
            tags=tuple(r.tags),
            excluded=r.is_excluded,
            business=r.business_flag,
            category_ids=tuple(r.category_ids or ()),
            total_minor=int(r.total or 0),
            note=r.note,
        )
    return LedgerRow(
        txn_id=r.id,
        account_id=r.account_id,
        amount=Money(int(r.amount_minor), Currency(r.currency.strip(), r.minor_units)),
        posted_on=r.posted_on,
        day=r.day,
        description=r.description_raw,
        source=r.source,
        kind=r.kind,
        merchant_id=r.merchant_id,
        bank_description=r.bank_description,
        provider_merchant=r.provider_merchant,
        provider_category=r.provider_category,
        provider_confidence=r.provider_confidence,
        current=current,
        arrived_at=r.arrived_at,
    )


class SqlClassifyStore(SqlVersionStore):
    async def reference(self) -> Reference:
        categories = (await self._s.execute(CATEGORIES)).all()
        merchants = (await self._s.execute(_MERCHANTS)).all()
        rules = (await self._s.execute(_RULES)).all()
        accounts = (await self._s.execute(ACCOUNTS)).all()
        return Reference(
            categories=[CategoryRow(r[0], r[1], r[2], r[3], r[4], r[5]) for r in categories],
            merchants=[(r[0], SystemMerchant(r[1], r[2], tuple(r[3]), r[4])) for r in merchants],
            rules=[RuleRow(r[0], _object(r[1]), _object(r[2]), r[3], r[4]) for r in rules],
            accounts={r[0]: AccountFacts(r[1], r[2]) for r in accounts},
            suggestions=await self.suggestions(),
            closed=await self.closed(),
        )

    async def closed(self) -> Closed:
        rows = (await self._s.execute(_CLOSED)).all()
        return Closed({r[0]: frozenset(r[1]) for r in rows})

    async def suggestions(self) -> Suggestions:
        accounts = frozenset((await self._s.execute(_AI_ACCOUNTS)).scalars())
        if not accounts:
            return Suggestions()
        names = (await self._s.execute(_NAMES)).scalars().all()
        answers = (await self._s.execute(_ANSWERS)).all()
        return Suggestions(
            accounts, tuple(names), {Question(r[0], r[1], r[2]): r[3] for r in answers}
        )

    async def add_answers(
        self,
        answers: Sequence[tuple[Question, UUID | None]],
        *,
        model: str,
        taxonomy: str,
        usage_id: UUID,
    ) -> None:
        if answers:
            await self._s.execute(
                _ADD_ANSWER,
                [
                    {
                        "id": uuid4(),
                        "descriptor": q.descriptor,
                        "direction": q.direction,
                        "kind": q.account_kind,
                        "model": model,
                        "taxonomy": taxonomy,
                        "category": category,
                        "usage": usage_id,
                    }
                    for q, category in answers
                ],
            )

    async def break_links(self) -> list[BrokenLink]:
        rows = (await self._s.execute(_BREAK)).all()
        return [BrokenLink(r[0], r[1]) for r in rows]

    async def rows(self, spans: Sequence[Span]) -> list[LedgerRow]:
        params: dict[str, list[date]] = {
            "starts": [s for s, _ in spans],
            "ends": [e for _, e in spans],
        }
        return [_row(r) for r in (await self._s.execute(_ROWS, params)).all()]

    async def links(self, txn_ids: Sequence[UUID]) -> list[LinkRow]:
        rows = (await self._s.execute(_LINKS, {"ids": list(txn_ids)})).all()
        return [LinkRow(Pair(r[0], r[1]), r[2]) for r in rows]

    async def add_links(self, pairs: Sequence[tuple[Pair, Decimal]], status: str) -> None:
        if pairs:
            await self._s.execute(
                _ADD_LINK,
                [
                    {
                        "id": uuid4(),
                        "out": p.out_id,
                        "in": p.in_id,
                        "score": score,
                        "status": status,
                        "engine": TRANSFERS_VERSION,
                    }
                    for p, score in pairs
                ],
            )

    async def drop_suggestions(self, pairs: Sequence[Pair]) -> None:
        if pairs:
            await self._s.execute(
                _DROP_SUGGESTION, [{"out": p.out_id, "in": p.in_id} for p in pairs]
            )

    async def save_merchants(self, updates: Sequence[MerchantUpdate]) -> None:
        if updates:
            await self._s.execute(
                _MERCHANT,
                [
                    {"id": u.txn_id, "key": u.key, "name": u.name, "engine": CATEGORIZE_VERSION}
                    for u in updates
                ],
            )

    async def update_rows(self, updates: Sequence[RowUpdate]) -> None:
        if updates:
            await self._s.execute(
                _UPDATE_ROW,
                [{"id": u.txn_id, "kind": u.kind, "merchant": u.merchant_id} for u in updates],
            )

    async def count_rule_hits(self, hits: Mapping[UUID, int], at: datetime) -> None:
        for rule_id, n in sorted(hits.items()):
            await self._s.execute(_RULE_HITS, {"id": rule_id, "n": n, "at": at})

    # ------------------------------------------------------------------ coverage (counts only)

    async def step_counts(self) -> dict[str, int]:
        return {r[0]: int(r[1]) for r in (await self._s.execute(_STEP_COUNTS)).all()}

    async def review_count(self) -> int:
        return int((await self._s.execute(_REVIEW_COUNT)).scalar_one())

    async def undecided_reasons(self) -> dict[str, int]:
        return {r[0]: int(r[1]) for r in (await self._s.execute(_UNDECIDED)).all()}

    async def askable(self) -> tuple[int, int]:
        r = (await self._s.execute(_ASKABLE)).one()
        return int(r[0]), int(r[1])

    async def link_counts(self) -> dict[str, int]:
        return {r[0]: int(r[1]) for r in (await self._s.execute(_LINK_COUNTS)).all()}

    async def provider_codes(self) -> list[tuple[str, str | None, int]]:
        rows = (await self._s.execute(_PROVIDER_CODES)).all()
        return [(r[0], r[1], int(r[2])) for r in rows]
