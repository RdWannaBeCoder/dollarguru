"""Properties of the M1.1 engines (docs/specs/M1.1.md §9)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from dollarguru.core.currency import CAD, USD
from dollarguru.core.money import Money
from dollarguru.engines.connection_health import (
    ConnStatus,
    ErrorCode,
    HealthState,
    Outcome,
    RunResult,
    after_run,
)
from dollarguru.engines.dedupe import Candidate, match_pending, similarity, suspected_duplicates

pytestmark = pytest.mark.property

ACCOUNTS = st.sampled_from([UUID(int=1), UUID(int=2)])
DAYS = st.dates(min_value=date(2026, 11, 1), max_value=date(2026, 12, 31))
TEXT = st.text(alphabet="abcdef #0123", max_size=20)


@st.composite
def candidates(draw: st.DrawFn, n: int) -> Candidate:
    pending = draw(st.booleans())
    day = draw(DAYS)
    return Candidate(
        txn_id=UUID(int=n),
        account_id=draw(ACCOUNTS),
        amount=Money(draw(st.integers(-5000, 5000)), draw(st.sampled_from([CAD, USD]))),
        description=draw(TEXT),
        posted_on=None if pending else day,
        authorized_on=day if pending else draw(st.none() | DAYS),
        identity=f"id{draw(st.integers(0, 3))}",
        external_id=f"ext-{n}",
    )


@given(TEXT, TEXT)
def test_similarity_symmetric_and_bounded(a: str, b: str) -> None:
    s = similarity(a, b)
    assert s == similarity(b, a)
    assert 0 <= s <= 1
    assert similarity(a, a) == 1


@given(
    st.lists(st.integers(0, 50), min_size=1, max_size=12, unique=True).flatmap(
        lambda ns: st.tuples(*(candidates(n) for n in ns))
    )
)
def test_pending_match_never_crosses_accounts_or_currencies(rows: tuple[Candidate, ...]) -> None:
    for posted in rows:
        found = match_pending(posted, rows)
        if found is None:
            continue
        pending = next(r for r in rows if r.txn_id == found)
        assert pending.pending
        assert pending.account_id == posted.account_id
        assert pending.amount.currency == posted.amount.currency


@given(
    st.lists(st.integers(0, 50), min_size=1, max_size=12, unique=True).flatmap(
        lambda ns: st.tuples(*(candidates(n) for n in ns))
    )
)
def test_duplicates_same_account_amount_and_never_self(rows: tuple[Candidate, ...]) -> None:
    for new in rows:
        for d in suspected_duplicates(new, rows, frozenset()):
            old = next(r for r in rows if r.txn_id == d.duplicate_of)
            assert d.txn_id == new.txn_id != old.txn_id
            assert old.account_id == new.account_id
            assert old.amount == new.amount
            assert old.identity != new.identity
        # a decision suppresses the pair forever
        decided = frozenset((new.txn_id, r.txn_id) for r in rows)
        assert suspected_duplicates(new, rows, decided) == []


RUNS = st.lists(
    st.tuples(
        st.sampled_from(list(Outcome)),
        st.none() | st.sampled_from(list(ErrorCode)),
        st.integers(1, 48),
    ),
    max_size=20,
)


@given(RUNS)
def test_health_state_machine_invariants(runs: list[tuple[Outcome, ErrorCode | None, int]]) -> None:
    t = datetime(2026, 12, 1, tzinfo=UTC)
    state = HealthState(ConnStatus.HEALTHY, t)
    last_ok: datetime | None = t
    for outcome, error, hours in runs:
        t += timedelta(hours=hours)
        state = after_run(state, RunResult(outcome, error, t), last_ok)
        assert state.status_since <= t
        if state.status is ConnStatus.HEALTHY:
            assert state.failure_count == 0
            assert state.first_failure_at is None
            last_ok = t
        elif state.status is not ConnStatus.DISABLED:
            assert state.failure_count >= 1
            assert state.first_failure_at is not None
