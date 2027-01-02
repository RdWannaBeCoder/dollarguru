"""What the documents services need from the outside (docs/specs/M1.2.md §3.2, §3.8).

Documents owns the stored statement files (`document`), what was read from them
(`extraction`) and the record of every Claude call (`llm_usage`). The connectivity import flow
calls in through `HouseholdDocuments` inside its own household transaction.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class DocumentRow:
    document_id: UUID
    person_id: UUID | None
    format: str
    blob_id: str | None  # None once deleted
    key_version: int
    content_hmac: str
    bytes: int
    pages: int | None
    captured_via: str
    uploaded_by: str
    created_at: datetime
    deleted_at: datetime | None


@dataclass(frozen=True, slots=True)
class NewDocument:
    document_id: UUID
    person_id: UUID | None
    format: str
    blob_id: str
    key_version: int
    content_hmac: str
    bytes: int
    pages: int | None
    captured_via: str
    uploaded_by: str


@dataclass(frozen=True, slots=True)
class ExtractionRow:
    extraction_id: UUID
    document_id: UUID
    version: int
    extractor: str
    status: str  # auto | needs_review | confirmed | rejected | failed
    result: Mapping[str, Any] | None
    checks: Mapping[str, Any]
    error_code: str | None
    llm_usage_id: UUID | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class NewExtraction:
    extraction_id: UUID
    document_id: UUID
    extractor: str
    status: str
    result: Mapping[str, Any] | None
    checks: Mapping[str, Any]
    error_code: str | None = None
    llm_usage_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class Usage:
    usage_id: UUID
    purpose: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_micros: int
    document_id: UUID | None


class DocumentStore(Protocol):
    async def by_content(self, content_hmac: str, uploaded_by: str) -> DocumentRow | None:
        """The live (not deleted) document with this content in the household."""
        ...

    async def referenced_blobs(self, blob_ids: Sequence[str]) -> set[str]:
        """Which of these blobs a live document still points at (the purge job keeps them)."""
        ...

    async def document(self, document_id: UUID) -> DocumentRow | None: ...
    async def insert(self, doc: NewDocument) -> bool:
        """False when the same content is already stored (unique per household)."""
        ...

    async def mark_deleted(self, document_id: UUID, at: datetime) -> str | None:
        """Forget the blob; returns its id for the caller to delete, None if already gone."""
        ...

    async def add_extraction(self, ext: NewExtraction) -> int:
        """Insert as the document's next version; returns the version."""
        ...

    async def extraction(self, extraction_id: UUID) -> ExtractionRow | None: ...
    async def decide(self, extraction_id: UUID, status: str, by: str, at: datetime) -> bool: ...
    async def add_usage(self, usage: Usage) -> None: ...
    async def spent_since(self, since: datetime, purpose: str | None = None) -> int:
        """US$ millionths spent on Claude calls by the household since `since`."""
        ...


@dataclass(frozen=True, slots=True)
class ReaderAnswer:
    """One Claude call: its JSON answer (or a refusal) and what it cost in tokens."""

    model: str  # the model that answered (a fallback may answer for the one asked)
    input_tokens: int
    output_tokens: int
    data: Mapping[str, Any] | None  # None when declined or cut off
    stop_reason: str


class StatementReader(Protocol):
    """Sends one PDF to Claude with the fixed prompt and schema. No tools, no other data."""

    async def read(self, pdf: bytes) -> ReaderAnswer: ...
