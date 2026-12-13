"""Properties of the identity rules (docs/specs/M0.4.md §7)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from dollarguru.contexts.identity.domain import household, tokens
from dollarguru.contexts.identity.domain.errors import ConsentActiveError

pytestmark = pytest.mark.property
NOW = datetime(2026, 12, 13, 15, tzinfo=UTC)
POLICY = tokens.SessionPolicy()


@given(st.binary(min_size=32, max_size=32), st.sampled_from(list(tokens.TokenKind)))
def test_every_token_parses_back_to_its_hash_and_only_as_its_kind(
    entropy: bytes, kind: tokens.TokenKind
) -> None:
    raw = tokens.encode_token(kind, entropy)
    assert tokens.parse_token(raw, kind) == tokens.token_hash(raw)
    for other in tokens.TokenKind:
        if other is not kind:
            with pytest.raises(Exception):  # noqa: B017, PT011 - any refusal will do
                tokens.parse_token(raw, other)


@given(st.lists(st.integers(min_value=0, max_value=60), min_size=1, max_size=30))
def test_rotation_never_leaves_two_live_refresh_tokens(gaps: list[int]) -> None:
    """Simulate a family: each step presents either the live token or a spent one."""
    now = NOW
    live: list[int] = [0]  # indexes of unrevoked, unrotated rows
    rows: dict[int, dict[str, object]] = {0: {"rotated_at": None, "revoked": False, "child": None}}
    for step, gap in enumerate(gaps, start=1):
        now += timedelta(seconds=gap)
        presented = step % 3 == 0 and step > 1  # every third step replays the previous token
        target = max(rows) - 1 if presented and max(rows) >= 1 else max(rows)
        row = rows[target]
        child = row["child"]
        outcome = tokens.decide_refresh(
            tokens.StoredRefresh(
                NOW + timedelta(days=30),
                NOW + timedelta(days=180),
                row["rotated_at"],  # type: ignore[arg-type]
                NOW if row["revoked"] else None,
                child is not None and bool(rows[child]["revoked"]),  # type: ignore[index]
            ),
            now,
            POLICY,
        )
        if outcome in (tokens.RefreshOutcome.ROTATE, tokens.RefreshOutcome.RETRY):
            if outcome is tokens.RefreshOutcome.RETRY and child is not None:
                rows[child]["revoked"] = True  # type: ignore[index]
            row["rotated_at"] = row["rotated_at"] or now
            new = max(rows) + 1
            rows[new] = {"rotated_at": None, "revoked": False, "child": None}
            row["child"] = new
        elif outcome is tokens.RefreshOutcome.REUSE:
            for r in rows.values():
                r["revoked"] = True
        live = [i for i, r in rows.items() if r["rotated_at"] is None and not r["revoked"]]
        assert len(live) <= 1


@given(
    st.lists(
        st.tuples(
            st.sampled_from(["p1", "p2", None]),
            st.sampled_from(sorted(household.GRANTABLE_KINDS)),
            st.booleans(),
        ),
        max_size=40,
    )
)
def test_any_grant_revoke_sequence_keeps_one_active_consent(
    ops: list[tuple[str | None, household.ConsentKind, bool]],
) -> None:
    active: list[household.ActiveConsent] = []
    for person, kind, grant in ops:
        current = household.ActiveConsent(person, kind)
        if grant:
            try:
                household.check_can_grant(kind, person, active)
                active.append(current)
            except ConsentActiveError:
                assert current in active
        elif current in active:
            active.remove(current)
        assert len(active) == len(set(active))
