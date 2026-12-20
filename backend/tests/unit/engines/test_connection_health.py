from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from dollarguru.engines.connection_health import (
    BACKOFF,
    DEFAULT_MIN_REFRESH,
    SYNC_INTERVAL,
    SYNC_JITTER,
    AccountStatus,
    ConnStatus,
    ErrorCode,
    HealthState,
    Outcome,
    RunResult,
    account_status,
    after_run,
    jitter,
    next_sync_at,
    refresh_allowed,
)

T0 = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)
CONN = UUID("00000000-0000-4000-8000-000000000001")


def ok(at: datetime) -> RunResult:
    return RunResult(Outcome.SUCCESS, None, at)


def fail(at: datetime, error: ErrorCode | None, outcome: Outcome = Outcome.FAILED) -> RunResult:
    return RunResult(outcome, error, at)


def test_success_makes_healthy_and_clears_failures() -> None:
    state = HealthState(ConnStatus.DEGRADED, T0, T0, 2)
    out = after_run(state, ok(T0 + timedelta(hours=1)), T0 - timedelta(hours=5))
    assert out == HealthState(ConnStatus.HEALTHY, T0 + timedelta(hours=1), None, 0)


def test_status_since_kept_when_status_unchanged() -> None:
    state = HealthState(ConnStatus.HEALTHY, T0)
    assert after_run(state, ok(T0 + timedelta(hours=6)), T0).status_since == T0


@pytest.mark.parametrize("error", [ErrorCode.AUTH_REQUIRED, ErrorCode.MFA_REQUIRED])
def test_auth_errors_need_reauth_at_once(error: ErrorCode) -> None:
    out = after_run(HealthState(ConnStatus.HEALTHY, T0), fail(T0, error), T0)
    assert (out.status, out.first_failure_at, out.failure_count) == (
        ConnStatus.NEEDS_REAUTH,
        T0,
        1,
    )


def test_consent_revoked_disables_and_disabled_is_sticky() -> None:
    out = after_run(HealthState(ConnStatus.HEALTHY, T0), fail(T0, ErrorCode.CONSENT_REVOKED), T0)
    assert out.status is ConnStatus.DISABLED
    assert after_run(out, ok(T0 + timedelta(hours=1)), T0) is out


def test_transient_failure_degrades_then_breaks_after_72h() -> None:
    last_ok = T0
    state = after_run(
        HealthState(ConnStatus.HEALTHY, T0),
        fail(T0 + timedelta(hours=1), ErrorCode.INSTITUTION_DOWN),
        last_ok,
    )
    assert state.status is ConnStatus.DEGRADED
    assert state.first_failure_at == T0 + timedelta(hours=1)
    almost = after_run(state, fail(T0 + timedelta(hours=71), ErrorCode.PROVIDER_ERROR), last_ok)
    assert almost.status is ConnStatus.DEGRADED
    assert almost.status_since == T0 + timedelta(hours=1)
    assert almost.first_failure_at == T0 + timedelta(hours=1)
    broken = after_run(almost, fail(T0 + timedelta(hours=72), ErrorCode.RATE_LIMITED), last_ok)
    assert (broken.status, broken.failure_count) == (ConnStatus.BROKEN, 3)


def test_no_previous_success_counts_from_first_failure() -> None:
    state = HealthState(ConnStatus.DEGRADED, T0, T0, 1)
    out = after_run(state, fail(T0 + timedelta(hours=73), None, Outcome.PARTIAL), None)
    assert out.status is ConnStatus.BROKEN


def test_next_sync_backoff_then_schedule() -> None:
    for count, wait in enumerate(BACKOFF, start=1):
        state = HealthState(ConnStatus.DEGRADED, T0, T0, count)
        assert next_sync_at(CONN, state, fail(T0, ErrorCode.INSTITUTION_DOWN)) == T0 + wait
    state = HealthState(ConnStatus.DEGRADED, T0, T0, len(BACKOFF) + 1)
    later = next_sync_at(CONN, state, fail(T0, ErrorCode.INSTITUTION_DOWN))
    assert later is not None
    assert abs(later - (T0 + SYNC_INTERVAL)) <= SYNC_JITTER


def test_next_sync_after_success_and_non_transient_errors() -> None:
    healthy = HealthState(ConnStatus.HEALTHY, T0)
    at = next_sync_at(CONN, healthy, ok(T0))
    assert at == T0 + SYNC_INTERVAL + jitter(CONN, T0)
    bad = HealthState(ConnStatus.DEGRADED, T0, T0, 1)
    at2 = next_sync_at(CONN, bad, fail(T0, ErrorCode.BAD_DATA))
    assert at2 == T0 + SYNC_INTERVAL + jitter(CONN, T0)


@pytest.mark.parametrize("status", [ConnStatus.DISABLED, ConnStatus.NEEDS_REAUTH])
def test_next_sync_waits_for_repair(status: ConnStatus) -> None:
    assert next_sync_at(CONN, HealthState(status, T0, T0, 1), fail(T0, None)) is None


def test_jitter_is_deterministic_and_bounded() -> None:
    values = {jitter(CONN, T0 + timedelta(minutes=i)) for i in range(200)}
    assert all(abs(v) <= SYNC_JITTER for v in values)
    assert len(values) > 100
    assert jitter(CONN, T0) == jitter(CONN, T0)


def test_refresh_rate_limit() -> None:
    assert refresh_allowed(None, T0, DEFAULT_MIN_REFRESH) is None
    assert refresh_allowed(T0, T0 + timedelta(minutes=5), DEFAULT_MIN_REFRESH) == timedelta(
        minutes=10
    )
    assert refresh_allowed(T0, T0 + timedelta(minutes=15), DEFAULT_MIN_REFRESH) is None


def test_account_status() -> None:
    h = ConnStatus.HEALTHY
    assert account_status(linked=False, unlinked=False, connection=None, running=False) is (
        AccountStatus.MANUAL
    )
    assert account_status(linked=True, unlinked=True, connection=h, running=False) is (
        AccountStatus.DISCONNECTED
    )
    assert account_status(linked=True, unlinked=False, connection=None, running=False) is (
        AccountStatus.DISCONNECTED
    )
    assert (
        account_status(linked=True, unlinked=False, connection=ConnStatus.DISABLED, running=True)
        is AccountStatus.DISCONNECTED
    )
    assert account_status(linked=True, unlinked=False, connection=h, running=True) is (
        AccountStatus.SYNCING
    )
    assert account_status(linked=True, unlinked=False, connection=h, running=False) is (
        AccountStatus.SYNCED
    )
    assert (
        account_status(linked=True, unlinked=False, connection=ConnStatus.BROKEN, running=False)
        is AccountStatus.NEEDS_ATTENTION
    )
