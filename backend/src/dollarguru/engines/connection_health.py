"""Connection status, retry and scheduling rules (docs/specs/M1.1.md §3.4, §3.7, §3.11).

Pure: the caller passes `as_of` and the outcome of the run that just finished. The thresholds are
product rules (PRD Module 16 and NFR-036), not statutory numbers, so they live here rather than
in a ruleset.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

ENGINE_VERSION = "connection_health/1"

# A scheduled sync every 6 h (docs/02 §3.1 says 4-6 h; Plaid refreshes about daily, so more
# often adds little). Jitter spreads connections so they do not all start on the same minute.
SYNC_INTERVAL = timedelta(hours=6)
SYNC_JITTER = timedelta(minutes=30)
# Transient failures retry quickly a few times, then fall back to the normal schedule.
BACKOFF = (timedelta(minutes=5), timedelta(minutes=20), timedelta(minutes=80))
# Failing for 72 h after the last success turns `degraded` into `broken` (NFR-036's window).
BROKEN_AFTER = timedelta(hours=72)
# A connection the app opens while its last success is older than this gets a fresh sync.
APP_OPEN_REFRESH_AFTER = timedelta(hours=1)
# The default floor between two manual refreshes; an adapter may ask for more.
DEFAULT_MIN_REFRESH = timedelta(minutes=15)


class ConnStatus(StrEnum):
    """`conn_status` in the database."""

    HEALTHY = "healthy"
    DEGRADED = "degraded"
    NEEDS_REAUTH = "needs_reauth"
    BROKEN = "broken"
    DISABLED = "disabled"


class ErrorCode(StrEnum):
    """Provider errors normalized by each adapter (spec §3.1)."""

    AUTH_REQUIRED = "auth_required"
    MFA_REQUIRED = "mfa_required"
    INSTITUTION_DOWN = "institution_down"
    RATE_LIMITED = "rate_limited"
    PROVIDER_ERROR = "provider_error"
    BAD_DATA = "bad_data"
    CONSENT_REVOKED = "consent_revoked"
    INTERNAL = "internal"


class Outcome(StrEnum):
    SUCCESS = "success"
    PARTIAL = "partial"  # some pages committed, then a failure
    FAILED = "failed"


# Errors the user has to fix: retrying cannot help, so they wait for a repair.
NEEDS_USER = frozenset({ErrorCode.AUTH_REQUIRED, ErrorCode.MFA_REQUIRED})
# Errors that a quick retry may clear.
TRANSIENT = frozenset(
    {
        ErrorCode.INSTITUTION_DOWN,
        ErrorCode.RATE_LIMITED,
        ErrorCode.PROVIDER_ERROR,
        ErrorCode.INTERNAL,
    }
)


class AccountStatus(StrEnum):
    """FR-009: what each account shows."""

    SYNCED = "synced"
    SYNCING = "syncing"
    NEEDS_ATTENTION = "needs_attention"
    DISCONNECTED = "disconnected"
    MANUAL = "manual"


@dataclass(frozen=True, slots=True)
class HealthState:
    status: ConnStatus
    status_since: datetime
    first_failure_at: datetime | None = None
    failure_count: int = 0


@dataclass(frozen=True, slots=True)
class RunResult:
    outcome: Outcome
    error: ErrorCode | None
    finished_at: datetime


def after_run(state: HealthState, run: RunResult, last_success_at: datetime | None) -> HealthState:
    """The connection's state once `run` has finished.

    `last_success_at` is the previous success (before this run). A disabled connection stays
    disabled: only an explicit repair or re-link re-enables it.
    """
    if state.status is ConnStatus.DISABLED:
        return state
    if run.outcome is Outcome.SUCCESS:
        return _moved(state, ConnStatus.HEALTHY, run.finished_at, None, 0)
    error = run.error or ErrorCode.INTERNAL
    first = state.first_failure_at or run.finished_at
    count = state.failure_count + 1
    if error is ErrorCode.CONSENT_REVOKED:
        return _moved(state, ConnStatus.DISABLED, run.finished_at, first, count)
    if error in NEEDS_USER:
        return _moved(state, ConnStatus.NEEDS_REAUTH, run.finished_at, first, count)
    since_success = last_success_at or first
    status = (
        ConnStatus.BROKEN
        if run.finished_at - since_success >= BROKEN_AFTER
        else ConnStatus.DEGRADED
    )
    return _moved(state, status, run.finished_at, first, count)


def _moved(
    state: HealthState,
    status: ConnStatus,
    at: datetime,
    first_failure_at: datetime | None,
    failure_count: int,
) -> HealthState:
    since = state.status_since if status is state.status else at
    return HealthState(status, since, first_failure_at, failure_count)


def jitter(connection_id: UUID, at: datetime) -> timedelta:
    """A deterministic offset in [-SYNC_JITTER, +SYNC_JITTER] for this connection and run time."""
    digest = hashlib.sha256(f"{connection_id}|{at.isoformat()}".encode()).digest()
    span = int(SYNC_JITTER.total_seconds())
    offset = int.from_bytes(digest[:8], "big") % (2 * span + 1) - span
    return timedelta(seconds=offset)


def next_sync_at(connection_id: UUID, state: HealthState, run: RunResult) -> datetime | None:
    """When the scheduler should sync this connection next; None waits for a repair.

    A transient failure retries after 5, 20 and 80 minutes, then on the normal schedule.
    """
    if state.status in {ConnStatus.DISABLED, ConnStatus.NEEDS_REAUTH}:
        return None
    if run.outcome is not Outcome.SUCCESS and run.error in TRANSIENT:
        step = state.failure_count - 1
        if 0 <= step < len(BACKOFF):
            return run.finished_at + BACKOFF[step]
    return run.finished_at + SYNC_INTERVAL + jitter(connection_id, run.finished_at)


def refresh_allowed(
    last_started_at: datetime | None, as_of: datetime, min_refresh: timedelta
) -> timedelta | None:
    """None when a manual refresh may start now, else how long to wait (FR-008 rate limit)."""
    if last_started_at is None:
        return None
    wait = last_started_at + min_refresh - as_of
    return wait if wait > timedelta(0) else None


def account_status(
    *, linked: bool, unlinked: bool, connection: ConnStatus | None, running: bool
) -> AccountStatus:
    """FR-009 status for one account. `linked` means it has at least one provider link."""
    if not linked:
        return AccountStatus.MANUAL
    if unlinked or connection is None or connection is ConnStatus.DISABLED:
        return AccountStatus.DISCONNECTED
    if running:
        return AccountStatus.SYNCING
    if connection is ConnStatus.HEALTHY:
        return AccountStatus.SYNCED
    return AccountStatus.NEEDS_ATTENTION
