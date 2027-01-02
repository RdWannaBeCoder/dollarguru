"""SQL implementation of DocumentStore (dg_app, household RLS)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.documents.application.ports import (
    DocumentRow,
    ExtractionRow,
    NewDocument,
    NewExtraction,
    Usage,
)

_DOC_COLS = (
    "id, person_id, format, blob_id, key_version, content_hmac, bytes, pages, captured_via, "
    "uploaded_by, created_at, deleted_at"
)
_BY_CONTENT = text(
    f"SELECT {_DOC_COLS} FROM document WHERE content_hmac = :h AND uploaded_by = :by "  # noqa: S608  # nosec B608 - constant column list
    "AND deleted_at IS NULL"
)
_DOC = text(f"SELECT {_DOC_COLS} FROM document WHERE id = :id")  # noqa: S608  # nosec B608 - constant column list
_INSERT_DOC = text(
    "INSERT INTO document (id, household_id, person_id, format, blob_id, key_version, "
    "content_hmac, bytes, pages, captured_via, uploaded_by) VALUES (:id, app_household(), "
    ":person_id, :format, :blob_id, :key_version, :content_hmac, :bytes, :pages, :captured_via, "
    ":uploaded_by) ON CONFLICT (household_id, uploaded_by, content_hmac) "
    "WHERE deleted_at IS NULL DO NOTHING"
)
_DELETE_DOC = text(
    "UPDATE document d SET deleted_at = :at, blob_id = NULL FROM document old "
    "WHERE d.id = :id AND old.id = d.id AND d.deleted_at IS NULL "
    "RETURNING CASE WHEN NOT app_blob_shared(old.blob_id, d.id) THEN old.blob_id END"
)
_ADD_EXTRACTION = text(
    "INSERT INTO extraction (id, household_id, document_id, version, extractor, status, result, "
    "checks, error_code, llm_usage_id) SELECT :id, app_household(), :document_id, "
    "COALESCE(max(version), 0) + 1, :extractor, :status, CAST(:result AS jsonb), "
    "CAST(:checks AS jsonb), :error_code, :usage FROM extraction WHERE document_id = :document_id "
    "RETURNING version"
)
_EXTRACTION = text(
    "SELECT id, document_id, version, extractor, status, result, checks, error_code, "
    "llm_usage_id, created_at FROM extraction WHERE id = :id"
)
_DECIDE = text(
    "UPDATE extraction SET status = :status, decided_by = :by, decided_at = :at "
    "WHERE id = :id AND status IN ('auto', 'needs_review')"
)
_ADD_USAGE = text(
    "INSERT INTO llm_usage (id, household_id, purpose, model, input_tokens, output_tokens, "
    "cost_micros, document_id) VALUES (:id, app_household(), :purpose, :model, :tin, :tout, "
    ":cost, :document_id)"
)
_SPENT = text(
    "SELECT COALESCE(sum(cost_micros), 0) FROM llm_usage WHERE created_at >= :since "
    "AND (CAST(:purpose AS text) IS NULL OR purpose = :purpose)"
)


def _json(value: Any) -> Mapping[str, Any] | None:
    if value is None:
        return None
    return value if isinstance(value, dict) else json.loads(value)


def _doc(r: Any) -> DocumentRow:
    return DocumentRow(
        document_id=r.id,
        person_id=r.person_id,
        format=r.format,
        blob_id=r.blob_id,
        key_version=r.key_version,
        content_hmac=r.content_hmac,
        bytes=r.bytes,
        pages=r.pages,
        captured_via=r.captured_via,
        uploaded_by=r.uploaded_by,
        created_at=r.created_at,
        deleted_at=r.deleted_at,
    )


_REFERENCED_BLOBS = text("SELECT blob_id FROM document WHERE blob_id = ANY (CAST(:ids AS text[]))")


class SqlDocumentStore:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def referenced_blobs(self, blob_ids: Sequence[str]) -> set[str]:
        if not blob_ids:
            return set()
        rows = await self._s.execute(_REFERENCED_BLOBS, {"ids": list(blob_ids)})
        return {str(r[0]) for r in rows}

    async def by_content(self, content_hmac: str, uploaded_by: str) -> DocumentRow | None:
        row = (await self._s.execute(_BY_CONTENT, {"h": content_hmac, "by": uploaded_by})).first()
        return _doc(row) if row else None

    async def document(self, document_id: UUID) -> DocumentRow | None:
        row = (await self._s.execute(_DOC, {"id": document_id})).first()
        return _doc(row) if row else None

    async def insert(self, doc: NewDocument) -> bool:
        result = await self._s.execute(
            _INSERT_DOC,
            {
                "id": doc.document_id,
                "person_id": doc.person_id,
                "format": doc.format,
                "blob_id": doc.blob_id,
                "key_version": doc.key_version,
                "content_hmac": doc.content_hmac,
                "bytes": doc.bytes,
                "pages": doc.pages,
                "captured_via": doc.captured_via,
                "uploaded_by": doc.uploaded_by,
            },
        )
        return int(getattr(result, "rowcount", 0) or 0) == 1

    async def mark_deleted(self, document_id: UUID, at: datetime) -> str | None:
        row = (await self._s.execute(_DELETE_DOC, {"id": document_id, "at": at})).first()
        return None if row is None or row[0] is None else str(row[0])

    async def add_extraction(self, ext: NewExtraction) -> int:
        row = (
            await self._s.execute(
                _ADD_EXTRACTION,
                {
                    "id": ext.extraction_id,
                    "document_id": ext.document_id,
                    "extractor": ext.extractor,
                    "status": ext.status,
                    "result": None if ext.result is None else json.dumps(ext.result),
                    "checks": json.dumps(dict(ext.checks), sort_keys=True),
                    "error_code": ext.error_code,
                    "usage": ext.llm_usage_id,
                },
            )
        ).one()
        return int(row[0])

    async def extraction(self, extraction_id: UUID) -> ExtractionRow | None:
        r = (await self._s.execute(_EXTRACTION, {"id": extraction_id})).first()
        if r is None:
            return None
        return ExtractionRow(
            extraction_id=r.id,
            document_id=r.document_id,
            version=r.version,
            extractor=r.extractor,
            status=r.status,
            result=_json(r.result),
            checks=_json(r.checks) or {},
            error_code=r.error_code,
            llm_usage_id=r.llm_usage_id,
            created_at=r.created_at,
        )

    async def decide(self, extraction_id: UUID, status: str, by: str, at: datetime) -> bool:
        result = await self._s.execute(
            _DECIDE, {"id": extraction_id, "status": status, "by": by, "at": at}
        )
        return int(getattr(result, "rowcount", 0) or 0) == 1

    async def add_usage(self, usage: Usage) -> None:
        await self._s.execute(
            _ADD_USAGE,
            {
                "id": usage.usage_id,
                "purpose": usage.purpose,
                "model": usage.model,
                "tin": usage.input_tokens,
                "tout": usage.output_tokens,
                "cost": usage.cost_micros,
                "document_id": usage.document_id,
            },
        )

    async def spent_since(self, since: datetime, purpose: str | None = None) -> int:
        params = {"since": since, "purpose": purpose}
        return int((await self._s.execute(_SPENT, params)).scalar_one())
