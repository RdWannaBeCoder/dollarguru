"""Sign in with Apple identity-token claim checks (Apple: "Verifying a user").

The signature, algorithm, issuer and audience are checked where the key is (infrastructure).
This module checks what needs the injected clock and the server's challenge, so tests can pin
time and the rules stay pure.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from dollarguru.contexts.identity.domain.errors import InvalidCredentialsError, TokenExpiredError

APPLE_ISSUER = "https://appleid.apple.com"
LEEWAY = timedelta(seconds=60)
MAX_TOKEN_AGE = timedelta(minutes=10)


@dataclass(frozen=True, slots=True)
class AppleIdentity:
    sub: str
    email: str | None
    email_verified: bool
    is_private_email: bool


def nonce_for(challenge: bytes) -> str:
    """The nonce the client passes to Apple: hex sha256 of the server's challenge."""
    return hashlib.sha256(challenge).hexdigest()


def _bool(value: object) -> bool:
    # Apple has sent these as JSON booleans and as the strings "true"/"false".
    return value is True or value == "true"


def _instant(claims: Mapping[str, object], name: str) -> datetime:
    value = claims.get(name)
    if not isinstance(value, int) or isinstance(value, bool):
        raise InvalidCredentialsError(f"identity token has no numeric {name}")
    return datetime.fromtimestamp(value, UTC)


def check_identity_claims(
    claims: Mapping[str, object], *, now: datetime, expected_nonce: str
) -> AppleIdentity:
    exp = _instant(claims, "exp")
    iat = _instant(claims, "iat")
    if now > exp + LEEWAY:
        raise TokenExpiredError("identity token expired")
    if iat > now + LEEWAY or now - iat > MAX_TOKEN_AGE + LEEWAY:
        raise InvalidCredentialsError("identity token issued at an implausible time")
    if claims.get("nonce") != expected_nonce:
        raise InvalidCredentialsError("identity token nonce does not match the challenge")
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub:
        raise InvalidCredentialsError("identity token has no subject")
    email = claims.get("email")
    return AppleIdentity(
        sub=sub,
        email=email if isinstance(email, str) and email else None,
        email_verified=_bool(claims.get("email_verified")),
        is_private_email=_bool(claims.get("is_private_email")),
    )
