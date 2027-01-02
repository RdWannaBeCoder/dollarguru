"""The console's operator views and the audit viewer (docs/specs/M0.8.md §3.4-§3.6).

Reads run on the read-only `dg_ops` role (system data only) or, for a household's own audit
chain, on `dg_app` in that household's scope. Job retry/cancel run on `dg_jobctl`, which can
only call two audited database functions.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from dollarguru.contexts.platform.domain.ops_health import HealthSnapshot

JOB_STATUSES = ("todo", "doing", "succeeded", "failed", "cancelled", "aborted")
PAGE_SIZE = 50


@dataclass(frozen=True, slots=True)
class JobFilter:
    status: str | None = None
    queue: str | None = None
    task: str | None = None
    before_id: int | None = None
    limit: int = PAGE_SIZE


@dataclass(frozen=True, slots=True)
class JobRow:
    id: int
    task_name: str
    queue_name: str
    status: str
    attempts: int
    scheduled_at: datetime | None
    last_event_at: datetime | None


@dataclass(frozen=True, slots=True)
class JobsView:
    rows: Sequence[JobRow]
    counts: Mapping[str, Mapping[str, int]]  # window ("1h", "24h", "7d") -> status -> count
    queues: Sequence[str]
    tasks: Sequence[str]
    next_before_id: int | None


@dataclass(frozen=True, slots=True)
class AuditFilter:
    action: str | None = None
    actor: str | None = None
    target_kind: str | None = None
    since: datetime | None = None
    until: datetime | None = None
    before_id: int | None = None
    limit: int = PAGE_SIZE


@dataclass(frozen=True, slots=True)
class AuditRowView:
    id: int
    at: datetime
    actor: str
    action: str
    target_kind: str | None
    target_id: str | None
    meta: Mapping[str, object]
    hidden: bool = False  # about something this person can't see: only who and when


@dataclass(frozen=True, slots=True)
class ActivityEntry:
    id: int
    at: datetime
    by: str | None
    action: str
    subject: str | None


@dataclass(frozen=True, slots=True)
class ActivityPage:
    entries: list[ActivityEntry]
    next_before: int | None


@dataclass(frozen=True, slots=True)
class AuditPage:
    rows: Sequence[AuditRowView]
    next_before_id: int | None


class OpsReader(Protocol):
    async def health_snapshot(self, expected_revision: str, now: datetime) -> HealthSnapshot: ...

    async def jobs(self, flt: JobFilter, now: datetime) -> JobsView: ...


class AuditReader(Protocol):
    async def page(self, flt: AuditFilter) -> AuditPage: ...


class JobControl(Protocol):
    async def retry(self, job_id: int, actor: str) -> bool: ...

    async def cancel(self, job_id: int, actor: str) -> bool: ...
