"""SQL implementation of ImportStore (dg_app, household RLS), plus the intake file area."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.connectivity.application.import_ports import BatchRow, VoidCounts

_BATCH_COLS = (
    "id, status, format, captured_via, created_by, created_at, updated_at, document_id, "
    "intake_id, extraction_id, connection_id, needs, seq, parser, institution_id, person_id, "
    "options, counts, checks_ok, error_code, period_from, period_to, committed_by, committed_at, "
    "undone_at, duplicate_of"
)
_INSERT = text(
    "INSERT INTO import_batch (id, household_id, status, format, captured_via, created_by, "
    "created_at, updated_at, intake_id, person_id, options) VALUES (:id, app_household(), "
    ":status, :format, :captured_via, :created_by, :created_at, :created_at, :intake_id, "
    ":person_id, CAST(:options AS jsonb))"
)
_SAVE = text(
    "UPDATE import_batch SET status = :status, updated_at = :updated_at, "
    "document_id = :document_id, intake_id = :intake_id, extraction_id = :extraction_id, "
    "connection_id = :connection_id, needs = :needs, seq = :seq, parser = :parser, "
    "institution_id = :institution_id, person_id = :person_id, "
    "options = CAST(:options AS jsonb), counts = CAST(:counts AS jsonb), checks_ok = :checks_ok, "
    "error_code = :error_code, period_from = :period_from, period_to = :period_to, "
    "committed_by = :committed_by, committed_at = :committed_at, undone_at = :undone_at, "
    "duplicate_of = :duplicate_of WHERE id = :id"
)
_BATCH = text(f"SELECT {_BATCH_COLS} FROM import_batch WHERE id = :id")  # noqa: S608  # nosec B608 - constant column list
_BATCH_LOCK = text(f"SELECT {_BATCH_COLS} FROM import_batch WHERE id = :id FOR UPDATE")  # noqa: S608  # nosec B608 - constant column list
_RECENT = text(
    f"SELECT {_BATCH_COLS} FROM import_batch ORDER BY created_at DESC, id DESC LIMIT :limit"  # noqa: S608  # nosec B608 - constant column list
)
_OF_DOCUMENT = text(
    f"SELECT {_BATCH_COLS} FROM import_batch WHERE document_id = :doc "  # noqa: S608  # nosec B608 - constant column list
    "ORDER BY created_at DESC, id DESC"
)
_COMMITTED_AFTER = text(
    f"SELECT {_BATCH_COLS} FROM import_batch WHERE connection_id = :conn "  # noqa: S608  # nosec B608 - constant column list
    "AND status = 'committed' AND seq > :seq ORDER BY seq"
)
_NEXT_SEQ = text("SELECT app_next_import_seq(:conn)")
_FILE_CONN = text("SELECT app_file_route(CAST(:inst AS uuid), CAST(:person AS uuid))")
# Someone without a login has nobody to import for them but the others.
_IMPORTS_FOR = text(
    "SELECT EXISTS (SELECT 1 FROM person WHERE id = :person "
    "AND (user_id IS NULL OR id = app_person() OR app_full_view()))"
)
_CREATE_CONN = text(
    "INSERT INTO connection (id, household_id, institution_id, person_id, adapter, display_name, "
    "status) VALUES (:id, app_household(), :inst, :person, 'file', :name, 'healthy')"
)
_ACCOUNT_FOR_NUMBER = text(
    "SELECT account_id FROM provider_account_link WHERE account_number_hmac = :h "
    "AND unlinked_at IS NULL AND NOT account_id = ANY (app_closed_accounts()) "
    "ORDER BY first_seen_at LIMIT 1"
)
_SET_NUMBER = text(
    "UPDATE provider_account_link SET account_number_hmac = :h "
    "WHERE connection_id = :conn AND external_account_id = :ext"
)
_INSTITUTION_NAME = text("SELECT name FROM institution WHERE id = :id")
_INSTITUTION = text("SELECT id, name FROM institution WHERE key = :key")
_MAPPINGS = text("SELECT header_signature, mapping FROM import_profile")
_SAVE_MAPPING = text(
    "INSERT INTO import_profile (id, household_id, header_signature, mapping, created_by) "
    "VALUES (:id, app_household(), :sig, CAST(:mapping AS jsonb), :by) "
    "ON CONFLICT (household_id, header_signature) DO UPDATE SET mapping = EXCLUDED.mapping, "
    "created_by = EXCLUDED.created_by, created_at = now()"
)
_INTAKE_KEY = text("SELECT version, public_key FROM intake_key ORDER BY version DESC LIMIT 1")
_PUBLISH = text(
    "INSERT INTO intake_key (version, public_key) VALUES (:v, :k) ON CONFLICT (version) DO NOTHING"
)
# Transactions a batch brought in: their first raw record came from it, or any of their raw
# records did and no live (committed, not undone) source still vouches for them.
_BATCH_RAWS = "ARRAY(SELECT id FROM raw_record WHERE import_batch_id = :b)"
_ORPHANED = (
    "t.raw_record_ids && " + _BATCH_RAWS + " AND NOT EXISTS ("  # noqa: S608  # nosec B608 - constant fragments
    "SELECT 1 FROM raw_record r "
    "WHERE r.id = ANY (t.raw_record_ids) AND r.import_batch_id IS DISTINCT FROM :b "
    "AND (r.import_batch_id IS NULL OR app_import_stands(r.import_batch_id)))"
)
_ANNOTATED = text(
    "SELECT count(*) FROM txn t WHERE t.voided_at IS NULL AND " + _ORPHANED + " AND ("  # noqa: S608  # nosec B608 - constant fragments
    # Only what a person did blocks an undo; automatic categories and links don't (M1.8 §2).
    "(SELECT a.step FROM txn_annotation a WHERE a.txn_id = t.id ORDER BY a.version DESC LIMIT 1) "
    "= 'person' OR EXISTS (SELECT 1 FROM transfer_link l WHERE l.status = 'linked' "
    "AND l.method = 'user' AND (l.out_txn_id = t.id OR l.in_txn_id = t.id)))"
)
_VOID_TXNS = text(
    "UPDATE txn t SET voided_at = :at, void_reason = 'import_undone', "  # noqa: S608  # nosec B608 - constant fragments
    "updated_seq = t.updated_seq + 1 WHERE t.voided_at IS NULL AND " + _ORPHANED + " "
    "RETURNING t.account_id, COALESCE(t.posted_on, (t.authorized_at AT TIME ZONE 'UTC')::date)"
)
_VOID_BALANCES = text(
    "UPDATE balance_observation SET voided_at = :at WHERE source = 'file_import' "
    "AND voided_at IS NULL AND source_ref LIKE :ref RETURNING account_id"
)
_CONSENT = text(
    "INSERT INTO consent (id, household_id, person_id, kind, scope, granted_at) VALUES "
    "(:id, app_household(), :person, 'llm_document_extraction', CAST(:scope AS jsonb), :at) "
    # Asking again for the same file (Claude was unreachable) finds the answer already given.
    "ON CONFLICT (household_id, person_id, kind, (scope ->> 'document_id')) "
    "WHERE revoked_at IS NULL DO NOTHING"
)


def _json(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    return dict(value) if isinstance(value, dict) else json.loads(value)


def _row(r: Any) -> BatchRow:
    return BatchRow(
        batch_id=r.id,
        status=r.status,
        format=r.format,
        captured_via=r.captured_via,
        created_by=r.created_by,
        created_at=r.created_at,
        updated_at=r.updated_at,
        document_id=r.document_id,
        intake_id=r.intake_id,
        extraction_id=r.extraction_id,
        connection_id=r.connection_id,
        needs=r.needs,
        seq=r.seq,
        parser=r.parser,
        institution_id=r.institution_id,
        person_id=r.person_id,
        options=_json(r.options),
        counts=_json(r.counts),
        checks_ok=r.checks_ok,
        error_code=r.error_code,
        period_from=r.period_from,
        period_to=r.period_to,
        committed_by=r.committed_by,
        committed_at=r.committed_at,
        undone_at=r.undone_at,
        duplicate_of=r.duplicate_of,
    )


# An upload still waits for the worker while its batch has no document and isn't finished.
_AWAITING = text(
    "SELECT intake_id FROM import_batch WHERE intake_id = ANY (CAST(:ids AS uuid[])) "
    "AND document_id IS NULL AND status NOT IN ('discarded', 'failed', 'undone', 'committed')"
)


class SqlImportStore:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def awaiting_intakes(self, intake_ids: Sequence[UUID]) -> set[UUID]:
        if not intake_ids:
            return set()
        rows = await self._s.execute(_AWAITING, {"ids": [str(i) for i in intake_ids]})
        return {UUID(str(r[0])) for r in rows}

    async def intake_key(self) -> tuple[int, bytes] | None:
        row = (await self._s.execute(_INTAKE_KEY)).first()
        return None if row is None else (int(row[0]), bytes(row[1]))

    async def publish_intake_key(self, version: int, public_key: bytes) -> None:
        await self._s.execute(_PUBLISH, {"v": version, "k": public_key})

    async def insert_batch(self, batch: BatchRow) -> None:
        await self._s.execute(
            _INSERT,
            {
                "id": batch.batch_id,
                "status": batch.status,
                "format": batch.format,
                "captured_via": batch.captured_via,
                "created_by": batch.created_by,
                "created_at": batch.created_at,
                "intake_id": batch.intake_id,
                "person_id": batch.person_id,
                "options": json.dumps(dict(batch.options), sort_keys=True),
            },
        )

    async def save_batch(self, batch: BatchRow) -> None:
        await self._s.execute(
            _SAVE,
            {
                "id": batch.batch_id,
                "status": batch.status,
                "updated_at": batch.updated_at,
                "document_id": batch.document_id,
                "intake_id": batch.intake_id,
                "extraction_id": batch.extraction_id,
                "connection_id": batch.connection_id,
                "needs": batch.needs,
                "seq": batch.seq,
                "parser": batch.parser,
                "institution_id": batch.institution_id,
                "person_id": batch.person_id,
                "options": json.dumps(dict(batch.options), sort_keys=True),
                "counts": json.dumps(dict(batch.counts), sort_keys=True),
                "checks_ok": batch.checks_ok,
                "error_code": batch.error_code,
                "period_from": batch.period_from,
                "period_to": batch.period_to,
                "committed_by": batch.committed_by,
                "committed_at": batch.committed_at,
                "undone_at": batch.undone_at,
                "duplicate_of": batch.duplicate_of,
            },
        )

    async def batch(self, batch_id: UUID, *, lock: bool = False) -> BatchRow | None:
        row = (await self._s.execute(_BATCH_LOCK if lock else _BATCH, {"id": batch_id})).first()
        return _row(row) if row else None

    async def batches(self, limit: int) -> list[BatchRow]:
        return [_row(r) for r in (await self._s.execute(_RECENT, {"limit": limit})).all()]

    async def latest_batch_of(self, document_id: UUID) -> BatchRow | None:
        found = await self.batches_of(document_id)
        return found[0] if found else None

    async def batches_of(self, document_id: UUID) -> list[BatchRow]:
        rows = (await self._s.execute(_OF_DOCUMENT, {"doc": document_id})).all()
        return [_row(r) for r in rows]

    async def committed_after(self, connection_id: UUID, seq: int) -> list[BatchRow]:
        rows = (await self._s.execute(_COMMITTED_AFTER, {"conn": connection_id, "seq": seq})).all()
        return [_row(r) for r in rows]

    async def next_seq(self, connection_id: UUID) -> int:
        return int((await self._s.execute(_NEXT_SEQ, {"conn": connection_id})).scalar_one())

    async def file_connection(
        self, institution_id: UUID | None, person_id: UUID | None
    ) -> UUID | None:
        row = (
            await self._s.execute(_FILE_CONN, {"inst": institution_id, "person": person_id})
        ).first()
        return None if row is None else row[0]

    async def me(self) -> UUID | None:
        return (await self._s.execute(text("SELECT app_person()"))).scalar()

    async def may_import_for(self, person_id: UUID) -> bool:
        return bool((await self._s.execute(_IMPORTS_FOR, {"person": person_id})).scalar())

    async def out_of_sight(self, batch_id: UUID) -> bool:
        found = await self._s.execute(text("SELECT app_import_out_of_sight(:b)"), {"b": batch_id})
        return bool(found.scalar())

    async def create_file_connection(
        self,
        connection_id: UUID,
        institution_id: UUID | None,
        person_id: UUID | None,
        display_name: str,
    ) -> None:
        await self._s.execute(
            _CREATE_CONN,
            {
                "id": connection_id,
                "inst": institution_id,
                "person": person_id,
                "name": display_name,
            },
        )

    async def account_for_number(self, number_hmac: str) -> UUID | None:
        row = (await self._s.execute(_ACCOUNT_FOR_NUMBER, {"h": number_hmac})).first()
        return None if row is None else row[0]

    async def set_link_number(
        self, connection_id: UUID, external_account_id: str, number_hmac: str
    ) -> None:
        await self._s.execute(
            _SET_NUMBER, {"h": number_hmac, "conn": connection_id, "ext": external_account_id}
        )

    async def institution_by_key(self, key: str) -> tuple[UUID, str] | None:
        row = (await self._s.execute(_INSTITUTION, {"key": key})).first()
        return None if row is None else (row[0], row[1])

    async def institution_name(self, institution_id: UUID) -> str | None:
        return (await self._s.execute(_INSTITUTION_NAME, {"id": institution_id})).scalar()

    async def saved_mappings(self) -> dict[str, Mapping[str, Any]]:
        rows = (await self._s.execute(_MAPPINGS)).all()
        return {r[0]: _json(r[1]) for r in rows}

    async def save_mapping(
        self, profile_id: UUID, signature: str, mapping: Mapping[str, Any], by: str
    ) -> None:
        await self._s.execute(
            _SAVE_MAPPING,
            {
                "id": profile_id,
                "sig": signature,
                "mapping": json.dumps(dict(mapping), sort_keys=True),
                "by": by,
            },
        )

    async def annotated_txns(self, batch_id: UUID) -> int:
        return int((await self._s.execute(_ANNOTATED, {"b": batch_id})).scalar_one())

    async def void_batch(self, batch_id: UUID, at: datetime) -> VoidCounts:
        txns = (await self._s.execute(_VOID_TXNS, {"b": batch_id, "at": at})).all()
        balances = (
            await self._s.execute(_VOID_BALANCES, {"at": at, "ref": f"import:{batch_id}|%"})
        ).all()
        accounts = sorted({r[0] for r in txns} | {r[0] for r in balances})
        days = [r[1] for r in txns if r[1] is not None]
        return VoidCounts(
            len(txns),
            len(balances),
            tuple(accounts),
            min(days, default=None),
            max(days, default=None),
        )

    async def grant_llm_consent(
        self, consent_id: UUID, person_id: UUID | None, document_id: UUID, at: datetime
    ) -> None:
        await self._s.execute(
            _CONSENT,
            {
                "id": consent_id,
                "person": person_id,
                "scope": json.dumps({"document_id": str(document_id)}),
                "at": at,
            },
        )


_SAFE = re.compile(r"^[0-9a-f-]{36}$")


class FileIntakeStore:
    """`<root>/intake/<household>/<intake id>`: sealed to the worker's intake key, 0600."""

    def __init__(self, root: Path) -> None:
        self._root = root / "intake"

    def _path(self, household_id: UUID, intake_id: UUID) -> Path:
        h, i = str(household_id), str(intake_id)
        if not (_SAFE.match(h) and _SAFE.match(i)):  # pragma: no cover - UUIDs always match
            raise ValueError("bad intake path")
        return self._root / h / i

    def put(self, household_id: UUID, intake_id: UUID, sealed: bytes) -> None:
        path = self._path(household_id, intake_id)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(sealed)
            fh.flush()
            os.fsync(fh.fileno())

    def get(self, household_id: UUID, intake_id: UUID) -> bytes | None:
        path = self._path(household_id, intake_id)
        return path.read_bytes() if path.exists() else None

    def delete(self, household_id: UUID, intake_id: UUID) -> None:
        self._path(household_id, intake_id).unlink(missing_ok=True)

    def households(self) -> list[UUID]:
        if not self._root.is_dir():
            return []
        return sorted(UUID(p.name) for p in self._root.iterdir() if _SAFE.match(p.name))

    def stale(self, household_id: UUID, before: datetime) -> list[UUID]:
        base = self._root / str(household_id)
        if not base.is_dir():
            return []
        cutoff = before.timestamp()
        return sorted(
            UUID(p.name)
            for p in base.iterdir()
            if _SAFE.match(p.name) and p.stat().st_mtime < cutoff
        )
