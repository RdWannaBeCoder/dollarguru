"""Invitation codes, the number both screens show, and an invitation's status (M1.12 §4.1)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from dollarguru.contexts.identity.domain.errors import InvalidInputError
from dollarguru.contexts.identity.domain.invitations import (
    CODE_BYTES,
    InvitationStatus,
    code_hash,
    make_code,
    make_match_number,
    status_of,
)

NOW = datetime(2027, 1, 2, tzinfo=UTC)
ENTROPY = st.binary(min_size=CODE_BYTES, max_size=CODE_BYTES)


def test_a_code_is_easy_to_read_aloud() -> None:
    assert make_code(bytes(CODE_BYTES)) == "0000-0000-0000-0000"
    assert make_code(b"\xff" * CODE_BYTES) == "ZZZZ-ZZZZ-ZZZZ-ZZZZ"
    with pytest.raises(InvalidInputError):
        make_code(b"short")


@given(ENTROPY, ENTROPY)
def test_every_bit_of_the_code_counts(one: bytes, other: bytes) -> None:
    code = make_code(one)
    assert not set(code) & set("ILOU")
    assert (code == make_code(other)) == (one == other)


@given(ENTROPY)
def test_a_code_typed_by_hand_is_recognised(entropy: bytes) -> None:
    code = make_code(entropy)
    for typed in (
        code.lower(),
        code.replace("-", ""),
        f" {code.replace('-', ' ')} ",
        code.replace("0", "O").replace("1", "l"),
        code.replace("1", "i"),
    ):
        assert code_hash(typed) == code_hash(code)


@pytest.mark.parametrize("typed", ["", "ABCD", "0000-0000-0000-000U", "é" * 16, "0" * 17])
def test_what_cannot_be_a_code(typed: str) -> None:
    assert code_hash(typed) is None


def test_the_number_always_has_six_digits() -> None:
    assert make_match_number(b"\x00" * 8) == "000000"
    assert make_match_number((42).to_bytes(8)) == "000042"
    assert make_match_number((1_000_007).to_bytes(8)) == "000007"


@pytest.mark.parametrize(
    ("outcome", "claimed", "after", "expected"),
    [
        (None, False, -1, InvitationStatus.SENT),
        (None, True, -1, InvitationStatus.WAITING),
        (None, False, 0, InvitationStatus.EXPIRED),
        (None, True, 0, InvitationStatus.EXPIRED),
        ("confirmed", True, 5, InvitationStatus.CONFIRMED),
        ("declined", True, 5, InvitationStatus.DECLINED),
        ("cancelled", False, -1, InvitationStatus.CANCELLED),
    ],
)
def test_status(outcome: str | None, claimed: bool, after: int, expected: InvitationStatus) -> None:
    found = status_of(
        outcome=outcome, claimed=claimed, expires_at=NOW, now=NOW + timedelta(seconds=after)
    )
    assert found is expected
