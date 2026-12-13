"""Opaque session tokens and the refresh-rotation rules (docs/specs/M0.4.md §4.2).

Tokens are 256 random bits, base64url, with a prefix per kind so a leaked token is easy for a
secret scanner to spot. Only `token_hash(token)` is stored: a copy of the database yields no
usable token, and there is no signing key that could mint one.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from dollarguru.contexts.identity.domain.errors import InvalidCredentialsError, InvalidInputError

TOKEN_BYTES = 32
_B64_LEN = 43  # base64url of 32 bytes, unpadded


class TokenKind(StrEnum):
    ACCESS = "dga_"
    REFRESH = "dgr_"
    CONSOLE = "dgc_"


def encode_token(kind: TokenKind, entropy: bytes) -> str:
    """Build a token from fresh random bytes (the caller supplies `secrets.token_bytes(32)`)."""
    if len(entropy) != TOKEN_BYTES:
        raise InvalidInputError(f"a token needs exactly {TOKEN_BYTES} random bytes")
    return kind.value + base64.urlsafe_b64encode(entropy).rstrip(b"=").decode("ascii")


def parse_token(raw: str, kind: TokenKind) -> bytes:
    """Return the token's hash after checking its shape, or raise InvalidCredentialsError."""
    if not raw.startswith(kind.value) or len(raw) != len(kind.value) + _B64_LEN:
        raise InvalidCredentialsError("token has the wrong shape")
    body = raw.removeprefix(kind.value)
    try:
        decoded = base64.urlsafe_b64decode(body + "=")
    except binascii.Error, ValueError:
        raise InvalidCredentialsError("token is not base64url") from None
    if len(decoded) != TOKEN_BYTES:
        raise InvalidCredentialsError("token has the wrong length")
    return token_hash(raw)


def token_hash(raw: str) -> bytes:
    return hashlib.sha256(raw.encode("ascii")).digest()


@dataclass(frozen=True, slots=True)
class SessionPolicy:
    """Lifetimes. Settings, not rulesets: none of these is a statutory number."""

    access_ttl: timedelta = timedelta(minutes=15)
    refresh_idle_ttl: timedelta = timedelta(days=30)
    refresh_absolute_ttl: timedelta = timedelta(days=180)
    console_absolute_ttl: timedelta = timedelta(hours=12)
    console_idle_ttl: timedelta = timedelta(hours=1)
    step_up_ttl: timedelta = timedelta(minutes=5)
    ops_step_up_ttl: timedelta = timedelta(minutes=15)  # operator pages need a recent passkey
    retry_grace: timedelta = timedelta(seconds=10)
    clock_skew: timedelta = timedelta(seconds=120)
    challenge_ttl: timedelta = timedelta(minutes=5)

    def access_expiry(self, now: datetime, absolute: datetime) -> datetime:
        return min(now + self.access_ttl, absolute)

    def refresh_expiry(self, now: datetime, absolute: datetime) -> datetime:
        return min(now + self.refresh_idle_ttl, absolute)

    def console_expiry(self, now: datetime) -> datetime:
        return now + self.console_absolute_ttl


@dataclass(frozen=True, slots=True)
class StoredRefresh:
    """The parts of a stored session row that decide what a refresh does."""

    refresh_expires_at: datetime
    absolute_expires_at: datetime
    rotated_at: datetime | None
    revoked_at: datetime | None
    child_revoked: bool  # the session this one was rotated into has been revoked


class RefreshOutcome(StrEnum):
    ROTATE = "rotate"  # normal: spend this token, issue the next pair
    RETRY = "retry"  # the app retried within the grace window: replace the pair just issued
    REUSE = "reuse"  # a spent token came back: revoke the family
    EXPIRED = "expired"
    REVOKED = "revoked"


def decide_refresh(row: StoredRefresh, now: datetime, policy: SessionPolicy) -> RefreshOutcome:
    """What presenting this refresh token at `now` means.

    A retry inside the grace window is treated as a lost response (the app never saw the new
    pair), not as theft: the pair issued a moment ago is revoked and a fresh one issued, so there
    is still only one live token per family.
    """
    if row.revoked_at is not None:
        return RefreshOutcome.REVOKED
    if row.rotated_at is not None:
        if now - row.rotated_at <= policy.retry_grace and not row.child_revoked:
            return RefreshOutcome.RETRY
        return RefreshOutcome.REUSE
    if now >= row.refresh_expires_at or now >= row.absolute_expires_at:
        return RefreshOutcome.EXPIRED
    return RefreshOutcome.ROTATE


REFRESH_DOMAIN = "dg-refresh-v1"


def refresh_client_data(device_id: str, refresh_token: str, timestamp: datetime) -> bytes:
    """The exact bytes the phone signs with its App Attest key to prove possession on refresh."""
    stamp = timestamp.isoformat(timespec="seconds")
    digest = hashlib.sha256(refresh_token.encode("ascii")).hexdigest()
    return f"{REFRESH_DOMAIN}|{device_id}|{digest}|{stamp}".encode("ascii")


def timestamp_fresh(timestamp: datetime, now: datetime, policy: SessionPolicy) -> bool:
    return abs(now - timestamp) <= policy.clock_skew
