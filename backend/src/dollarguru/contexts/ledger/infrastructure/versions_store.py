"""SQL for transaction versions and the household's ledger lock (docs/specs/M1.8.md §3.6)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import Text

from dollarguru.contexts.ledger.application.versions import Split, Version, Versioned

_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended('ledger:' || app_household(), 0))")
_PLACE = text(
    "SELECT account_id, COALESCE(posted_on, (authorized_at AT TIME ZONE 'UTC')::date) "
    "FROM txn WHERE id = :id"
)
_CURRENT = text(
    "SELECT t.amount_minor, a.version, a.author, a.step, a.reason, a.needs_review, a.tags, "
    "a.is_excluded, a.business_flag, a.note, a.property_id, a.tax_relevance, a.engine_version, "
    "a.inputs_hash, a.edit_id FROM txn t LEFT JOIN LATERAL (SELECT * FROM txn_annotation x "
    "WHERE x.txn_id = t.id ORDER BY x.version DESC LIMIT 1) a ON true WHERE t.id = :id"
)
_SPLITS = text(
    "SELECT category_id, amount_minor, person_id, memo FROM txn_split "
    "WHERE txn_id = :id AND version = :version ORDER BY line"
)
_ADD_VERSION = text(
    "INSERT INTO txn_annotation (txn_id, version, household_id, note, tags, is_excluded, "
    "business_flag, property_id, tax_relevance, author, step, reason, needs_review, "
    "engine_version, inputs_hash, edit_id) VALUES (:txn_id, :version, app_household(), :note, "
    ":tags, :excluded, :business, :property_id, :tax_relevance, :author, :step, :reason, "
    ":needs_review, :engine_version, :inputs_hash, :edit_id)"
).bindparams(bindparam("tags", type_=ARRAY(Text())))
_ADD_SPLIT = text(
    "INSERT INTO txn_split (txn_id, version, line, household_id, category_id, amount_minor, "
    "person_id, memo) VALUES (:txn_id, :version, :line, app_household(), :category_id, "
    ":amount_minor, :person_id, :memo)"
)


class SqlVersionStore:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    @property
    def session(self) -> AsyncSession:
        """For a store with more statements in the same transaction."""
        return self._s

    async def lock_ledger(self) -> None:
        await self._s.execute(_LOCK)

    async def txn_place(self, txn_id: UUID) -> tuple[UUID, date | None] | None:
        r = (await self._s.execute(_PLACE, {"id": txn_id})).first()
        return (r[0], r[1]) if r is not None else None

    async def versioned(self, txn_id: UUID) -> Versioned | None:
        r = (await self._s.execute(_CURRENT, {"id": txn_id})).first()
        if r is None:
            return None
        if r.version is None:
            return Versioned(int(r.amount_minor), None)
        splits = (await self._s.execute(_SPLITS, {"id": txn_id, "version": r.version})).all()
        return Versioned(
            int(r.amount_minor),
            Version(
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
                splits=tuple(Split(s[0], int(s[1]), s[2], s[3]) for s in splits),
            ),
        )

    async def add_versions(self, versions: Sequence[tuple[UUID, Version]]) -> None:
        if not versions:
            return
        await self._s.execute(
            _ADD_VERSION,
            [
                {
                    "txn_id": txn_id,
                    "version": v.version,
                    "note": v.note,
                    "tags": list(v.tags),
                    "excluded": v.excluded,
                    "business": v.business,
                    "property_id": v.property_id,
                    "tax_relevance": v.tax_relevance,
                    "author": v.author,
                    "step": v.step,
                    "reason": v.reason,
                    "needs_review": v.needs_review,
                    "engine_version": v.engine_version,
                    "inputs_hash": v.inputs_hash,
                    "edit_id": v.edit_id,
                }
                for txn_id, v in versions
            ],
        )
        splits = [
            {
                "txn_id": txn_id,
                "version": v.version,
                "line": line,
                "category_id": s.category_id,
                "amount_minor": s.amount_minor,
                "person_id": s.person_id,
                "memo": s.memo,
            }
            for txn_id, v in versions
            for line, s in enumerate(v.splits, start=1)
        ]
        if splits:
            await self._s.execute(_ADD_SPLIT, splits)
