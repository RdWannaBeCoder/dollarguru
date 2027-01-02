"""Invitation codes and the number both phones show (docs/specs/M1.12.md §4.1).

A code is 80 random bits in Crockford's base 32: no I, L, O or U, so it can be read aloud and
typed. Only its hash is stored. Knowing it is not enough to get in: an owner compares the
number on both phones and confirms.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from enum import StrEnum

from dollarguru.contexts.identity.domain.errors import InvalidInputError

CODE_BYTES = 10
NUMBER_BYTES = 8
CODE_LENGTH = 16
LIFETIME = timedelta(days=7)
TIME_TO_CONFIRM = timedelta(days=1)  # at least, once the code was entered
MAX_OPEN = 10
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_READ_AS = str.maketrans({"O": "0", "I": "1", "L": "1", "-": None, " ": None})


class InvitationStatus(StrEnum):
    SENT = "sent"  # nobody entered the code yet
    WAITING = "waiting"  # someone did; an owner has to confirm them
    CONFIRMED = "confirmed"
    DECLINED = "declined"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


def status_of(
    *, outcome: str | None, claimed: bool, expires_at: datetime, now: datetime
) -> InvitationStatus:
    if outcome is not None:
        return InvitationStatus(outcome)
    if now >= expires_at:
        return InvitationStatus.EXPIRED
    return InvitationStatus.WAITING if claimed else InvitationStatus.SENT


def make_code(entropy: bytes) -> str:
    """Sixteen characters in groups of four."""
    if len(entropy) != CODE_BYTES:
        raise InvalidInputError(f"a code needs exactly {CODE_BYTES} random bytes")
    number = int.from_bytes(entropy)
    plain = "".join(_ALPHABET[number >> shift & 31] for shift in range(75, -1, -5))
    return "-".join(plain[i : i + 4] for i in range(0, CODE_LENGTH, 4))


def code_hash(typed: str) -> bytes | None:
    """The stored form of a code as someone typed it; None when it can't be one."""
    plain = typed.upper().translate(_READ_AS)
    if len(plain) != CODE_LENGTH or not set(plain) <= set(_ALPHABET):
        return None
    return hashlib.sha256(plain.encode("ascii")).digest()


def make_match_number(entropy: bytes) -> str:
    return f"{int.from_bytes(entropy) % 1_000_000:06d}"
