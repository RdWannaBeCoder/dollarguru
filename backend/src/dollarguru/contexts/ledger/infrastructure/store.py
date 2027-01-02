"""SQL for the ledger (docs/specs/M1.1.md §3.5), on one household-scoped dg_app session.

Every statement relies on RLS for the household: inserts file rows under `app_household()`, and
reads see only that household. Amounts are BIGINT minor units read back as `Money` with the
currency's minor units from the `currency` table.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.types import Uuid

from dollarguru.contexts.ledger.application.accounts import (
    AccountPatch,
    AccountRow,
    FindingRow,
    NewAccount,
    ReviewRow,
    TxnRow,
)
from dollarguru.contexts.ledger.application.manual import ManualTxnRow
from dollarguru.contexts.ledger.application.projection import BalanceInput, TxnInput
from dollarguru.contexts.ledger.infrastructure.versions_store import SqlVersionStore
from dollarguru.core.currency import Currency
from dollarguru.core.money import Money
from dollarguru.engines.data_quality import AccountSummary, Finding
from dollarguru.engines.dedupe import ENGINE_VERSION as DEDUPE_VERSION
from dollarguru.engines.dedupe import Candidate

_UPSERT_TXN = text(
    "INSERT INTO txn (id, household_id, account_id, connection_id, posted_on, authorized_at, "
    "amount_minor, currency, orig_amount_minor, orig_currency, fx_rate, fx_source, "
    "description_raw, kind, dedupe_key, source, source_ref, certainty, observed_at, "
    "raw_record_ids) VALUES (:id, app_household(), :account_id, :connection_id, :posted_on, "
    ":authorized_at, :amount_minor, :currency, :orig_amount_minor, :orig_currency, :fx_rate, "
    ":fx_source, :description, CAST(:kind AS txn_kind), :dedupe_key, "
    "CAST(:source AS data_source), :source_ref, CAST(:certainty AS certainty), :observed_at, "
    "ARRAY[CAST(:raw AS uuid)]) "
    # account_id moves with an accepted link suggestion (the same route, now on the right account).
    "ON CONFLICT (id) DO UPDATE SET account_id = EXCLUDED.account_id, "
    "posted_on = EXCLUDED.posted_on, "
    "authorized_at = EXCLUDED.authorized_at, amount_minor = EXCLUDED.amount_minor, "
    "currency = EXCLUDED.currency, orig_amount_minor = EXCLUDED.orig_amount_minor, "
    "orig_currency = EXCLUDED.orig_currency, fx_rate = EXCLUDED.fx_rate, "
    "fx_source = EXCLUDED.fx_source, description_raw = EXCLUDED.description_raw, "
    "dedupe_key = EXCLUDED.dedupe_key, certainty = EXCLUDED.certainty, "
    "observed_at = GREATEST(txn.observed_at, EXCLUDED.observed_at), "
    "raw_record_ids = CASE WHEN CAST(:raw AS uuid) = ANY (txn.raw_record_ids) "
    "THEN txn.raw_record_ids ELSE txn.raw_record_ids || CAST(:raw AS uuid) END, "
    # A row voided by an undone import comes back when another import sends it again (a new
    # raw record); re-projecting the undone batch's own raw records leaves it void (§3.1).
    "voided_at = CASE WHEN txn.void_reason = 'import_undone' "
    "AND NOT (CAST(:raw AS uuid) = ANY (txn.raw_record_ids)) THEN NULL ELSE txn.voided_at END, "
    "void_reason = CASE WHEN txn.void_reason = 'import_undone' "
    "AND NOT (CAST(:raw AS uuid) = ANY (txn.raw_record_ids)) THEN NULL ELSE txn.void_reason END, "
    "updated_seq = txn.updated_seq + 1 "
    # A re-projection that changes nothing writes nothing (INV-04, and no /v1/sync churn).
    # Replaying an older record the row already took in must not bring its values back for a
    # moment: a changed amount would collapse a person's split (M1.8 §3.6).
    "WHERE ((EXCLUDED.observed_at >= txn.observed_at) AND "
    "(txn.account_id, txn.posted_on, txn.authorized_at, txn.amount_minor, txn.currency, "
    "txn.orig_amount_minor, txn.description_raw, txn.certainty) IS DISTINCT FROM "
    "(EXCLUDED.account_id, EXCLUDED.posted_on, EXCLUDED.authorized_at, EXCLUDED.amount_minor, "
    "EXCLUDED.currency, EXCLUDED.orig_amount_minor, EXCLUDED.description_raw, EXCLUDED.certainty)) "
    "OR NOT (CAST(:raw AS uuid) = ANY (txn.raw_record_ids)) "
    "RETURNING (xmax = 0) AS inserted"
)
_CANDIDATES = text(
    "SELECT t.id, t.account_id, t.amount_minor, t.currency, c.minor_units, t.description_raw, "
    "t.posted_on, (t.authorized_at AT TIME ZONE 'UTC')::date AS authorized_on, "
    "t.connection_id, t.source_ref FROM txn t JOIN currency c ON c.code = t.currency "
    "WHERE t.account_id = :account_id AND t.superseded_by IS NULL AND t.voided_at IS NULL "
    "AND COALESCE(t.posted_on, (t.authorized_at AT TIME ZONE 'UTC')::date) "
    "BETWEEN :start AND :end"
)
_SUPERSEDE = text(
    "UPDATE txn SET superseded_by = :posted, updated_seq = updated_seq + 1 "
    "WHERE id = :pending AND superseded_by IS NULL AND id <> :posted"
)
_ENRICH = text(
    "INSERT INTO txn_enrichment (txn_id, household_id, bank_description, provider_merchant, "
    "provider_category, provider_confidence) SELECT t.id, t.household_id, :bank, :merchant, "
    "CAST(:category AS text), CAST(:confidence AS text) FROM txn t "
    # As for the row itself: an older record never replaces a newer one's wording.
    "WHERE t.id = :id AND t.observed_at <= :observed_at "
    "ON CONFLICT (txn_id) DO UPDATE SET bank_description = EXCLUDED.bank_description, "
    "provider_merchant = EXCLUDED.provider_merchant, "
    "provider_category = EXCLUDED.provider_category, "
    "provider_confidence = EXCLUDED.provider_confidence, updated_at = now() "
    "WHERE (txn_enrichment.bank_description, txn_enrichment.provider_merchant, "
    "txn_enrichment.provider_category, txn_enrichment.provider_confidence) IS DISTINCT FROM "
    "(EXCLUDED.bank_description, EXCLUDED.provider_merchant, EXCLUDED.provider_category, "
    "EXCLUDED.provider_confidence)"
)
_DECIDED = text(
    "SELECT txn_id, duplicate_of_txn_id FROM txn_duplicate_review "
    "WHERE txn_id = :txn AND status <> 'pending'"
)
_HOLD = text(
    "INSERT INTO txn_duplicate_review (id, household_id, txn_id, duplicate_of_txn_id, score, "
    "engine_version) VALUES (:id, app_household(), :txn, :dup, :score, :engine) "
    "ON CONFLICT (txn_id, duplicate_of_txn_id) DO NOTHING"
)
_BALANCE = text(
    "INSERT INTO balance_observation (account_id, household_id, as_of, current_minor, "
    "available_minor, limit_minor, currency, source, source_ref, certainty) VALUES "
    "(:account_id, app_household(), :as_of, :current, :available, :limit, :currency, "
    "CAST(:source AS data_source), :source_ref, CAST(:certainty AS certainty)) "
    "ON CONFLICT (account_id, as_of, source) WHERE source <> 'manual' AND voided_at IS NULL "
    "DO NOTHING"
)
_CREATE_ACCOUNT = text(
    "INSERT INTO account (id, household_id, name, kind, subtype, currency, jurisdiction, "
    "institution_id, registered_plan) VALUES (:id, app_household(), :name, "
    "CAST(:kind AS account_kind), :subtype, :currency, :jurisdiction, :institution_id, "
    "CAST(:plan AS registered_plan))"
)
_CREATE_MANUAL_ACCOUNT = text(
    "INSERT INTO account (id, household_id, name, kind, subtype, currency, jurisdiction, "
    "institution_id, opened_on) VALUES (:id, app_household(), :name, "
    "CAST(:kind AS account_kind), :subtype, :currency, :jurisdiction, :institution_id, :opened_on)"
)
_SET_OWNER = text(
    "INSERT INTO account_ownership (account_id, person_id, household_id, share_bps, visibility) "
    "VALUES (:account_id, :person_id, app_household(), :bps, "
    "COALESCE(CAST(:level AS visibility), app_new_account_level(:person_id)))"
)
_PERSONS = text("SELECT id FROM person WHERE household_id = app_household()")
_INSERT_MANUAL_TXN = text(
    "INSERT INTO txn (id, household_id, account_id, posted_on, amount_minor, currency, "
    "description_raw, kind, dedupe_key, source, certainty, observed_at) VALUES (:id, "
    "app_household(), :account_id, :posted_on, :amount_minor, :currency, :description, "
    "CAST(:kind AS txn_kind), :dedupe_key, 'manual', 'user_asserted', :observed_at)"
)
_MANUAL_TXN = text(
    "SELECT id, account_id, source::text, voided_at IS NOT NULL, superseded_by IS NOT NULL "
    "FROM txn WHERE id = :id"
)
_VOID_TXN = text(
    "UPDATE txn SET voided_at = :at, void_reason = :reason, updated_seq = updated_seq + 1 "
    "WHERE id = :id AND voided_at IS NULL"
)
_CREATE_OWNER = text(
    "INSERT INTO account_ownership (account_id, person_id, household_id, share_bps, visibility) "
    "VALUES (:account_id, :person_id, app_household(), 10000, app_new_account_level(:person_id))"
)
_MATCHING = text(
    "SELECT id, institution_id, currency, kind::text, (status = 'closed' OR closed_on IS NOT NULL) "
    "FROM account WHERE NOT id = ANY (app_unmatchable_accounts(CAST(:person AS uuid))) ORDER BY id"
)
_ACCOUNTS = text(
    "SELECT a.id, a.name, a.nickname, a.kind::text AS kind, a.subtype, "
    "a.registered_plan::text AS registered_plan, a.currency, a.institution_id, a.status, "
    "a.visibility::text AS visibility, b.current_minor, b.available_minor, b.as_of, "
    "b.currency AS b_currency, bc.minor_units AS b_mu "
    "FROM account a LEFT JOIN LATERAL (SELECT current_minor, available_minor, as_of, currency "
    "FROM balance_observation bo WHERE bo.account_id = a.id AND bo.voided_at IS NULL "
    "ORDER BY as_of DESC, ingested_at DESC LIMIT 1) b "
    "ON true LEFT JOIN currency bc ON bc.code = b.currency "
    "WHERE CAST(:id AS uuid) IS NULL OR a.id = CAST(:id AS uuid) "
    "ORDER BY a.kind, a.name, a.id"
)
_TXNS = text(
    "SELECT t.id, t.account_id, t.posted_on, t.authorized_at, t.amount_minor, t.currency, "
    "c.minor_units, COALESCE(t.description_clean, t.description_raw) AS description, "
    "t.kind::text AS kind, t.source::text AS source, t.certainty::text AS certainty, "
    "t.superseded_by, d.status AS review, d.id AS review_id "
    "FROM txn t JOIN currency c ON c.code = t.currency "
    "LEFT JOIN LATERAL (SELECT id, status FROM txn_duplicate_review r WHERE r.txn_id = t.id "
    "ORDER BY (status = 'pending') DESC, created_at DESC LIMIT 1) d ON true "
    "WHERE t.account_id = :account_id AND t.voided_at IS NULL "
    "AND (:superseded OR t.superseded_by IS NULL) "
    "AND (CAST(:before_day AS date) IS NULL OR "
    "(COALESCE(t.posted_on, DATE '9999-12-31'), t.id) < "
    "(CAST(:before_day AS date), CAST(:before_id AS uuid))) "
    "ORDER BY COALESCE(t.posted_on, DATE '9999-12-31') DESC, t.id DESC LIMIT :limit"
)
_RECENT = text(
    "SELECT amount_minor FROM txn WHERE account_id = :a AND superseded_by IS NULL "
    "AND voided_at IS NULL "
    "AND posted_on IS NOT NULL ORDER BY posted_on DESC, id DESC LIMIT 30"
)
_ACCOUNT_FACTS = text(
    "SELECT a.kind::text, (SELECT max(posted_on) FROM txn WHERE account_id = a.id "
    "AND voided_at IS NULL) AS last_on, "
    "EXISTS (SELECT 1 FROM txn WHERE account_id = a.id AND voided_at IS NULL) AS has_txns, "
    "(SELECT current_minor FROM balance_observation WHERE account_id = a.id AND voided_at IS NULL "
    " ORDER BY as_of DESC, ingested_at DESC LIMIT 1) AS latest "
    ", a.type_confirmed_at IS NOT NULL AS confirmed FROM account a WHERE a.id = :a"
)
_CONFIRM_TYPE = text("UPDATE account SET type_confirmed_at = :at WHERE id = :id")
_DAYS_WITH_PARTNERS = text(
    "WITH mine AS (SELECT id FROM txn WHERE account_id = :a AND voided_at IS NULL), "
    "ids AS (SELECT id FROM mine UNION "
    "SELECT l.out_txn_id FROM transfer_link l JOIN mine ON mine.id = l.in_txn_id "
    "WHERE l.status = 'linked' UNION "
    "SELECT l.in_txn_id FROM transfer_link l JOIN mine ON mine.id = l.out_txn_id "
    "WHERE l.status = 'linked'), "
    "days AS (SELECT COALESCE(t.posted_on, (t.authorized_at AT TIME ZONE 'UTC')::date) AS day "
    "FROM txn t JOIN ids ON ids.id = t.id) SELECT min(day), max(day) FROM days"
)
# The first day the latest balance value was seen: after the last observation with another value.
_UNCHANGED_SINCE = text(
    "WITH latest AS (SELECT current_minor FROM balance_observation WHERE account_id = :a "
    "AND voided_at IS NULL "
    "ORDER BY as_of DESC, ingested_at DESC LIMIT 1), "
    "changed AS (SELECT max(as_of) AS at FROM balance_observation "
    "WHERE account_id = :a AND voided_at IS NULL "
    "AND current_minor <> (SELECT current_minor FROM latest)) "
    "SELECT (min(as_of) AT TIME ZONE 'UTC')::date FROM balance_observation "
    "WHERE account_id = :a AND voided_at IS NULL "
    "AND as_of > COALESCE((SELECT at FROM changed), '-infinity')"
)
_SAVE_FINDING = text(
    "INSERT INTO data_quality_finding (id, household_id, account_id, check_kind, detail, "
    "engine_version, inputs_hash, first_seen_at, last_seen_at) VALUES (:id, app_household(), "
    ":account_id, :check, CAST(:detail AS jsonb), :engine, :hash, :at, :at) "
    "ON CONFLICT (account_id, check_kind) WHERE status = 'open' DO UPDATE SET "
    "detail = EXCLUDED.detail, engine_version = EXCLUDED.engine_version, "
    "inputs_hash = EXCLUDED.inputs_hash, last_seen_at = EXCLUDED.last_seen_at "
    "WHERE data_quality_finding.detail IS DISTINCT FROM EXCLUDED.detail"
)
# The newest finding of this kind was dismissed, and nothing about it has changed since.
_STILL_DISMISSED = text(
    "SELECT status = 'dismissed' AND detail = CAST(:detail AS jsonb) FROM data_quality_finding "
    "WHERE account_id = :account_id AND check_kind = :check "
    "ORDER BY first_seen_at DESC, resolved_at DESC NULLS FIRST LIMIT 1"
)
_OPEN_FINDINGS = text(
    "SELECT id, account_id, check_kind, detail, status, first_seen_at FROM data_quality_finding "
    "WHERE status = 'open' AND (CAST(:ids AS uuid[]) IS NULL OR account_id = ANY (:ids)) "
    "ORDER BY first_seen_at, id"
).bindparams(bindparam("ids", type_=ARRAY(Uuid())))
_FINDING = text(
    "SELECT id, account_id, check_kind, detail, status, first_seen_at FROM data_quality_finding "
    "WHERE id = :id"
)
_SET_FINDING = text(
    "UPDATE data_quality_finding SET status = :status, resolved_at = :at "
    "WHERE id = :id AND status = 'open'"
)
_REVIEW = text(
    "SELECT id, txn_id, duplicate_of_txn_id, status FROM txn_duplicate_review WHERE id = :id"
)
_PENDING_REVIEWS = text(
    "SELECT id, txn_id, duplicate_of_txn_id, status FROM txn_duplicate_review "
    "WHERE status = 'pending' ORDER BY created_at, id"
)
_DECIDE = text(
    "UPDATE txn_duplicate_review SET status = :status, decided_by = :actor, decided_at = :at "
    "WHERE id = :id AND status = 'pending'"
)


def _money(amount: int | None, code: str | None, minor_units: int | None) -> Money | None:
    if amount is None or code is None or minor_units is None:
        return None
    return Money(int(amount), Currency(code.strip(), int(minor_units)))


def _rowcount(result: Any) -> int:
    return int(getattr(result, "rowcount", 0) or 0)


class SqlLedgerStore(SqlVersionStore):
    # ------------------------------------------------------------------ projection

    async def upsert_txn(self, txn: TxnInput, dedupe_key: str) -> str:
        if txn.raw_record_id is None:
            raise ValueError("projected transactions come from a raw record")
        orig = txn.original_amount
        row = (
            await self._s.execute(
                _UPSERT_TXN,
                {
                    "id": txn.txn_id,
                    "account_id": txn.account_id,
                    "connection_id": txn.connection_id,
                    "posted_on": txn.posted_on,
                    "authorized_at": txn.authorized_at,
                    "amount_minor": txn.amount.amount_minor,
                    "currency": txn.amount.currency.code,
                    "orig_amount_minor": orig.amount_minor if orig else None,
                    "orig_currency": orig.currency.code if orig else None,
                    "fx_rate": txn.fx_rate,
                    "fx_source": "provider" if txn.fx_rate is not None else None,
                    "description": txn.description,
                    "kind": txn.resolved_kind,
                    "dedupe_key": dedupe_key,
                    "source": txn.source.value,
                    "source_ref": txn.external_id,
                    "certainty": txn.certainty.value,
                    "observed_at": txn.observed_at,
                    "raw": txn.raw_record_id,
                },
            )
        ).first()
        if row is None:
            return "unchanged"
        return "new" if row.inserted else "updated"

    async def save_enrichment(self, txn: TxnInput) -> bool:
        result = await self._s.execute(
            _ENRICH,
            {
                "id": txn.txn_id,
                "bank": txn.bank_description,
                "merchant": txn.provider_merchant,
                "category": txn.provider_category,
                "confidence": txn.provider_confidence,
                "observed_at": txn.observed_at,
            },
        )
        return _rowcount(result) == 1

    async def candidates(self, account_id: UUID, start: date, end: date) -> list[Candidate]:
        rows = (
            await self._s.execute(
                _CANDIDATES, {"account_id": account_id, "start": start, "end": end}
            )
        ).all()
        return [
            Candidate(
                txn_id=r.id,
                account_id=r.account_id,
                amount=Money(int(r.amount_minor), Currency(r.currency.strip(), r.minor_units)),
                description=r.description_raw,
                posted_on=r.posted_on,
                authorized_on=r.authorized_on,
                identity=f"{r.connection_id or 'none'}|{r.source_ref or r.id}",
                external_id=r.source_ref or "",
            )
            for r in rows
        ]

    async def supersede(self, pending_id: UUID, posted_id: UUID) -> bool:
        result = await self._s.execute(_SUPERSEDE, {"pending": pending_id, "posted": posted_id})
        return _rowcount(result) == 1

    async def decided_pairs(self, txn_id: UUID) -> frozenset[tuple[UUID, UUID]]:
        rows = (await self._s.execute(_DECIDED, {"txn": txn_id})).all()
        return frozenset((r[0], r[1]) for r in rows)

    async def hold_duplicate(
        self, txn_id: UUID, duplicate_of: UUID, score: Decimal, review_id: UUID
    ) -> bool:
        result = await self._s.execute(
            _HOLD,
            {
                "id": review_id,
                "txn": txn_id,
                "dup": duplicate_of,
                "score": score,
                "engine": DEDUPE_VERSION,
            },
        )
        return _rowcount(result) == 1

    async def add_balance(self, balance: BalanceInput) -> bool:
        result = await self._s.execute(
            _BALANCE,
            {
                "account_id": balance.account_id,
                "as_of": balance.as_of,
                "current": balance.current.amount_minor,
                "available": balance.available.amount_minor if balance.available else None,
                "limit": balance.limit.amount_minor if balance.limit else None,
                "currency": balance.current.currency.code,
                "source": balance.source.value,
                "source_ref": balance.source_ref,
                "certainty": balance.certainty.value,
            },
        )
        return _rowcount(result) == 1

    # ------------------------------------------------------------------ accounts

    async def create_account(self, new: NewAccount) -> None:
        await self._s.execute(
            _CREATE_ACCOUNT,
            {
                "id": new.account_id,
                "name": new.name,
                "kind": new.kind,
                "subtype": new.subtype,
                "currency": new.currency,
                "jurisdiction": new.jurisdiction,
                "institution_id": new.institution_id,
                "plan": new.registered_plan,
            },
        )
        if new.owner_person_id is not None:
            await self._s.execute(
                _CREATE_OWNER, {"account_id": new.account_id, "person_id": new.owner_person_id}
            )

    # ------------------------------------------------------------------ manual entry (M1.2)

    async def create_manual_account(self, new: NewAccount, *, opened_on: date | None) -> None:
        await self._s.execute(
            _CREATE_MANUAL_ACCOUNT,
            {
                "id": new.account_id,
                "name": new.name,
                "kind": new.kind,
                "subtype": new.subtype,
                "currency": new.currency,
                "jurisdiction": new.jurisdiction,
                "institution_id": new.institution_id,
                "opened_on": opened_on,
            },
        )

    async def add_owner(
        self, account_id: UUID, person_id: UUID, bps: int, level: str | None
    ) -> None:
        await self._s.execute(
            _SET_OWNER,
            {"account_id": account_id, "person_id": person_id, "bps": bps, "level": level},
        )

    async def me(self) -> UUID | None:
        return (await self._s.execute(text("SELECT app_person()"))).scalar()

    async def person_ids(self) -> frozenset[UUID]:
        return frozenset(r[0] for r in (await self._s.execute(_PERSONS)).all())

    async def insert_manual_txn(self, txn: TxnInput, dedupe_key: str) -> None:
        await self._s.execute(
            _INSERT_MANUAL_TXN,
            {
                "id": txn.txn_id,
                "account_id": txn.account_id,
                "posted_on": txn.posted_on,
                "amount_minor": txn.amount.amount_minor,
                "currency": txn.amount.currency.code,
                "description": txn.description,
                "kind": txn.resolved_kind,
                "dedupe_key": dedupe_key,
                "observed_at": txn.observed_at,
            },
        )

    async def manual_txn(self, txn_id: UUID) -> ManualTxnRow | None:
        r = (await self._s.execute(_MANUAL_TXN, {"id": txn_id})).first()
        return None if r is None else ManualTxnRow(r[0], r[1], r[2], bool(r[3]), bool(r[4]))

    async def void_txn(self, txn_id: UUID, reason: str, at: datetime) -> bool:
        result = await self._s.execute(_VOID_TXN, {"id": txn_id, "reason": reason, "at": at})
        return _rowcount(result) == 1

    async def accounts_for_matching(
        self, person_id: UUID | None
    ) -> list[tuple[UUID, UUID | None, str, str, bool]]:
        rows = (await self._s.execute(_MATCHING, {"person": person_id})).all()
        return [(r[0], r[1], r[2].strip(), r[3], bool(r[4])) for r in rows]

    async def account_currencies(self) -> dict[UUID, str]:
        rows = (await self._s.execute(text("SELECT id, currency FROM account"))).all()
        return {r[0]: r[1].strip() for r in rows}

    async def accounts(self, account_id: UUID | None = None) -> list[AccountRow]:
        rows = (await self._s.execute(_ACCOUNTS, {"id": account_id})).all()
        return [
            AccountRow(
                account_id=r.id,
                name=r.name,
                nickname=r.nickname,
                kind=r.kind,
                subtype=r.subtype,
                registered_plan=r.registered_plan,
                currency=r.currency.strip(),
                institution_id=r.institution_id,
                status=r.status,
                visibility=r.visibility,
                balance=_money(r.current_minor, r.b_currency, r.b_mu),
                balance_as_of=r.as_of,
                available=_money(r.available_minor, r.b_currency, r.b_mu),
            )
            for r in rows
        ]

    async def update_account(self, account_id: UUID, patch: AccountPatch) -> bool:
        sets: list[str] = []
        params: dict[str, object] = {"id": account_id}
        if patch.clear_nickname:
            sets.append("nickname = NULL")
        elif patch.nickname is not None:
            sets.append("nickname = :nickname")
            params["nickname"] = patch.nickname
        if patch.kind is not None:
            sets.append("kind = CAST(:kind AS account_kind)")
            params["kind"] = patch.kind
        if patch.subtype is not None:
            sets.append("subtype = :subtype")
            params["subtype"] = patch.subtype
        if patch.hidden is not None:
            sets.append("status = :status")
            params["status"] = "hidden" if patch.hidden else "active"
        if patch.clear_registered_plan:
            sets.append("registered_plan = NULL")
        elif patch.registered_plan is not None:
            sets.append("registered_plan = CAST(:plan AS registered_plan)")
            params["plan"] = patch.registered_plan
        if not sets:
            sets.append("name = name")
        sql = f"UPDATE account SET {', '.join(sets)} WHERE id = :id"  # noqa: S608  # nosec B608 - fixed fragments
        return _rowcount(await self._s.execute(text(sql), params)) == 1

    async def confirm_type(self, account_id: UUID, at: datetime) -> None:
        await self._s.execute(_CONFIRM_TYPE, {"id": account_id, "at": at})

    async def days_with_partners(self, account_id: UUID) -> tuple[date, date] | None:
        row = (await self._s.execute(_DAYS_WITH_PARTNERS, {"a": account_id})).one()
        return None if row[0] is None else (row[0], row[1])

    async def transactions(
        self,
        account_id: UUID,
        before: tuple[date | None, UUID] | None,
        limit: int,
        superseded: bool,
    ) -> list[TxnRow]:
        before_day = None
        before_id = None
        if before is not None:
            before_day = before[0] or date(9999, 12, 31)
            before_id = before[1]
        rows = (
            await self._s.execute(
                _TXNS,
                {
                    "account_id": account_id,
                    "superseded": superseded,
                    "before_day": before_day,
                    "before_id": before_id,
                    "limit": limit,
                },
            )
        ).all()
        return [
            TxnRow(
                txn_id=r.id,
                account_id=r.account_id,
                posted_on=r.posted_on,
                authorized_at=r.authorized_at,
                amount=Money(int(r.amount_minor), Currency(r.currency.strip(), r.minor_units)),
                description=r.description,
                kind=r.kind,
                source=r.source,
                certainty=r.certainty,
                superseded_by=r.superseded_by,
                duplicate_review=r.review,
                duplicate_review_id=r.review_id,
            )
            for r in rows
        ]

    # ------------------------------------------------------------------ data quality

    async def summaries(
        self,
        account_ids: Sequence[UUID],
        mismatches: Mapping[UUID, int],
        closed: frozenset[UUID],
        balances_capable: frozenset[UUID],
        guessed: Mapping[UUID, str],
    ) -> list[AccountSummary]:
        out: list[AccountSummary] = []
        for a in account_ids:
            facts = (await self._s.execute(_ACCOUNT_FACTS, {"a": a})).first()
            if facts is None:
                continue
            recent = [int(r[0]) for r in (await self._s.execute(_RECENT, {"a": a})).all()]
            unchanged = (await self._s.execute(_UNCHANGED_SINCE, {"a": a})).scalar_one_or_none()
            out.append(
                AccountSummary(
                    account_id=a,
                    kind=facts[0],
                    recent_amounts_minor=recent,
                    currency_mismatches=mismatches.get(a, 0),
                    latest_balance_minor=None if facts[3] is None else int(facts[3]),
                    balance_unchanged_since=unchanged,
                    last_activity_on=facts[1],
                    provider_reports_closed=a in closed,
                    adapter_reports_balances=a in balances_capable,
                    has_transactions=bool(facts[2]),
                    guessed_type=None if facts.confirmed else guessed.get(a),
                )
            )
        return out

    async def save_finding(
        self,
        finding: Finding,
        finding_id: UUID,
        engine_version: str,
        inputs_hash: str,
        at: datetime,
    ) -> bool:
        what = {
            "account_id": finding.account_id,
            "check": finding.check.value,
            "detail": json.dumps(dict(finding.detail), sort_keys=True),
        }
        if (await self._s.execute(_STILL_DISMISSED, what)).scalar_one_or_none():
            return False
        await self._s.execute(
            _SAVE_FINDING,
            {**what, "id": finding_id, "engine": engine_version, "hash": inputs_hash, "at": at},
        )
        return True

    async def resolve_findings_not_in(
        self, account_ids: Sequence[UUID], keep: set[tuple[UUID, str]], at: datetime
    ) -> int:
        resolved = 0
        for f in await self.open_findings(account_ids):
            if (f.account_id, f.check) not in keep:
                resolved += int(await self.set_finding_status(f.finding_id, "fixed", at))
        return resolved

    async def open_findings(self, account_ids: Sequence[UUID] | None = None) -> list[FindingRow]:
        ids = list(account_ids) if account_ids is not None else None
        rows = (await self._s.execute(_OPEN_FINDINGS, {"ids": ids})).all()
        return [_finding(r) for r in rows]

    async def finding(self, finding_id: UUID) -> FindingRow | None:
        row = (await self._s.execute(_FINDING, {"id": finding_id})).first()
        return _finding(row) if row is not None else None

    async def set_finding_status(self, finding_id: UUID, status: str, at: datetime) -> bool:
        result = await self._s.execute(_SET_FINDING, {"id": finding_id, "status": status, "at": at})
        return _rowcount(result) == 1

    # ------------------------------------------------------------------ duplicate review

    async def review(self, review_id: UUID) -> ReviewRow | None:
        row = (await self._s.execute(_REVIEW, {"id": review_id})).first()
        return ReviewRow(row[0], row[1], row[2], row[3]) if row is not None else None

    async def pending_reviews(self) -> list[ReviewRow]:
        rows = (await self._s.execute(_PENDING_REVIEWS)).all()
        return [ReviewRow(r[0], r[1], r[2], r[3]) for r in rows]

    async def decide_review(self, review_id: UUID, status: str, actor: str, at: datetime) -> bool:
        result = await self._s.execute(
            _DECIDE, {"id": review_id, "status": status, "actor": actor, "at": at}
        )
        return _rowcount(result) == 1


def _finding(r: Any) -> FindingRow:
    detail = r[3] if isinstance(r[3], dict) else json.loads(r[3] or "{}")
    return FindingRow(r[0], r[1], r[2], detail, r[4], r[5])
