"""What the statement-import services need (docs/specs/M1.2.md §3.1, §3.6, §3.7).

The import flow runs in two processes. The API (no key-encryption key) seals each upload to the
worker's intake key, records an `import_batch` and later commits the person's answers. The
worker opens the upload, stores it encrypted as a `document`, parses it in a sandboxed child
process and writes the preview. Ports here are implemented in `infrastructure/` and wired in
`entrypoints/`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Protocol
from uuid import UUID

from dollarguru.contexts.connectivity.application.ports import (
    Ids,
    JobDeferrer,
    Tx,
)
from dollarguru.contexts.documents.application.extraction import LlmSettings, StatementReader
from dollarguru.contexts.documents.application.ports import DocumentStore
from dollarguru.contexts.platform.application.keys import HouseholdCipher, HouseholdKeys
from dollarguru.core.clock import Clock

STATUSES = (
    "parsing",
    "needs_input",
    "extracting",
    "ready",
    "committed",
    "discarded",
    "failed",
    "undone",
)
OPEN_STATUSES = frozenset({"parsing", "needs_input", "extracting", "ready", "failed"})


@dataclass(frozen=True, slots=True)
class BatchRow:
    batch_id: UUID
    status: str
    format: str
    captured_via: str
    created_by: str
    created_at: datetime
    updated_at: datetime
    document_id: UUID | None = None
    intake_id: UUID | None = None
    extraction_id: UUID | None = None
    connection_id: UUID | None = None
    needs: str | None = None
    seq: int | None = None
    parser: str | None = None
    institution_id: UUID | None = None
    person_id: UUID | None = None
    options: Mapping[str, Any] = field(default_factory=dict[str, Any])
    counts: Mapping[str, int] = field(default_factory=dict[str, int])
    checks_ok: bool | None = None
    error_code: str | None = None
    period_from: date | None = None
    period_to: date | None = None
    committed_by: str | None = None
    committed_at: datetime | None = None
    undone_at: datetime | None = None
    duplicate_of: UUID | None = None


@dataclass(frozen=True, slots=True)
class VoidCounts:
    txns: int
    balances: int
    accounts: tuple[UUID, ...]
    first_day: date | None = None
    last_day: date | None = None


class ImportStore(Protocol):
    async def intake_key(self) -> tuple[int, bytes] | None:
        """The worker's newest published intake public key: (version, key)."""
        ...

    async def publish_intake_key(self, version: int, public_key: bytes) -> None: ...
    async def awaiting_intakes(self, intake_ids: Sequence[UUID]) -> set[UUID]:
        """Which of these uploads the worker has yet to open (the purge job keeps them)."""
        ...

    async def insert_batch(self, batch: BatchRow) -> None: ...
    async def save_batch(self, batch: BatchRow) -> None:
        """Write every mutable column of the batch (status, answers, preview fields)."""
        ...

    async def batch(self, batch_id: UUID, *, lock: bool = False) -> BatchRow | None: ...
    async def batches(self, limit: int) -> list[BatchRow]: ...
    async def latest_batch_of(self, document_id: UUID) -> BatchRow | None: ...
    async def batches_of(self, document_id: UUID) -> list[BatchRow]: ...
    async def me(self) -> UUID | None:
        """The signed-in person; None for a job."""
        ...

    async def may_import_for(self, person_id: UUID) -> bool:
        """Themselves, or someone who can't sign in."""
        ...

    async def out_of_sight(self, batch_id: UUID) -> bool:
        """Some rows the batch brought in are in an account this person can't see into."""
        ...

    async def committed_after(self, connection_id: UUID, seq: int) -> list[BatchRow]: ...
    async def next_seq(self, connection_id: UUID) -> int: ...
    async def file_connection(
        self, institution_id: UUID | None, person_id: UUID | None
    ) -> UUID | None: ...
    async def create_file_connection(
        self,
        connection_id: UUID,
        institution_id: UUID | None,
        person_id: UUID | None,
        display_name: str,
    ) -> None: ...
    async def account_for_number(self, number_hmac: str) -> UUID | None:
        """The ledger account a live link already maps this account-number hash to."""
        ...

    async def set_link_number(
        self, connection_id: UUID, external_account_id: str, number_hmac: str
    ) -> None: ...
    async def institution_by_key(self, key: str) -> tuple[UUID, str] | None: ...
    async def institution_name(self, institution_id: UUID) -> str | None: ...
    async def saved_mappings(self) -> dict[str, Mapping[str, Any]]: ...
    async def save_mapping(
        self, profile_id: UUID, signature: str, mapping: Mapping[str, Any], by: str
    ) -> None: ...
    async def annotated_txns(self, batch_id: UUID) -> int:
        """Transactions brought by the batch that carry a note, split or transfer link."""
        ...

    async def void_batch(self, batch_id: UUID, at: datetime) -> VoidCounts: ...
    async def grant_llm_consent(
        self, consent_id: UUID, person_id: UUID | None, document_id: UUID, at: datetime
    ) -> None: ...


class IntakeFiles(Protocol):
    """Sealed uploads waiting for the worker (`<blobs>/intake/<household>/<intake id>`)."""

    def put(self, household_id: UUID, intake_id: UUID, sealed: bytes) -> None: ...
    def get(self, household_id: UUID, intake_id: UUID) -> bytes | None: ...
    def delete(self, household_id: UUID, intake_id: UUID) -> None: ...
    def households(self) -> list[UUID]: ...
    def stale(self, household_id: UUID, before: datetime) -> list[UUID]: ...


class BlobRefLike(Protocol):
    @property
    def blob_id(self) -> str: ...
    @property
    def key_version(self) -> int: ...
    @property
    def size(self) -> int: ...


class DocumentBlobs(Protocol):
    def put(self, household_id: UUID, cipher: HouseholdCipher, data: bytes) -> BlobRefLike: ...
    async def get(self, household_id: UUID, keys: HouseholdKeys, blob_id: str) -> bytes: ...
    def delete(self, household_id: UUID, blob_id: str) -> bool: ...
    def households(self) -> list[UUID]: ...
    def stale(self, household_id: UUID, before: datetime) -> list[str]: ...


class StatementParser(Protocol):
    """Runs the parsers out of process (infrastructure/parse_sandbox.py)."""

    async def parse(
        self,
        data: bytes,
        *,
        as_of: date,
        options: Mapping[str, Any],
        saved: Mapping[str, Mapping[str, Any]],
    ) -> tuple[dict[str, Any], int | None]: ...

    async def pdf_amounts(self, data: bytes) -> list[str]: ...


class IntakeOpenerLike(Protocol):
    @property
    def version(self) -> int: ...
    @property
    def public_key(self) -> bytes: ...
    def open(self, sealed: bytes, aad: bytes) -> bytes: ...


class ImportJobs(JobDeferrer, Protocol):
    async def parse_import(self, household_id: UUID, batch_id: UUID) -> int | None: ...
    async def extract_import(self, household_id: UUID, batch_id: UUID) -> int | None: ...


class ImportTx(Tx, Protocol):
    @property
    def imports(self) -> ImportStore: ...
    @property
    def documents(self) -> DocumentStore: ...
    @property
    def jobs(self) -> ImportJobs: ...


class ImportWorkspace(Protocol):
    @property
    def clock(self) -> Clock: ...
    @property
    def ids(self) -> Ids: ...
    @property
    def intake(self) -> IntakeFiles: ...
    @property
    def blobs(self) -> DocumentBlobs: ...

    def tx(self, household_id: UUID) -> AbstractAsyncContextManager[ImportTx]: ...


class ImportJobWorkspace(ImportWorkspace, Protocol):
    """The worker's: it sees the whole household, and can look with one person's eyes."""

    def as_user(self, user_id: UUID) -> ImportWorkspace: ...


@dataclass(frozen=True, slots=True)
class WorkerTools:
    """What only the worker holds: the intake key, the sandbox and the Claude client."""

    opener: IntakeOpenerLike
    parser: StatementParser
    reader: StatementReader | None = None  # None when no Anthropic key is configured
    llm: LlmSettings = field(default_factory=LlmSettings)


__all__ = [
    "OPEN_STATUSES",
    "STATUSES",
    "BatchRow",
    "DocumentBlobs",
    "ImportJobWorkspace",
    "ImportJobs",
    "ImportStore",
    "ImportTx",
    "ImportWorkspace",
    "IntakeFiles",
    "StatementParser",
    "VoidCounts",
    "WorkerTools",
]
