"""Verify Sign in with Apple identity tokens against Apple's published keys.

Only RS256 is accepted (no `none`, no HMAC: the algorithm is pinned, never read from the token),
the key must come from Apple's JWKS by `kid`, and the issuer and audience must match. Time-based
claims and the nonce are checked by the domain with the injected clock.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any, Protocol

import httpx2
import jwt
from jwt.algorithms import RSAAlgorithm

from dollarguru.contexts.identity.domain.apple import APPLE_ISSUER
from dollarguru.contexts.identity.domain.errors import InvalidCredentialsError

APPLE_JWKS_URL = "https://appleid.apple.com/auth/keys"
REFETCH_AT_MOST_EVERY = timedelta(minutes=1)
CACHE_FOR = timedelta(hours=24)


class KeySource(Protocol):
    async def key(self, kid: str) -> Any:
        """The RSA public key for `kid`, or None if Apple does not publish it."""
        ...


def keys_from_jwks(document: Mapping[str, object]) -> dict[str, Any]:
    keys: dict[str, Any] = {}
    entries = document.get("keys")
    if not isinstance(entries, list):
        return keys
    for entry in entries:  # pyright: ignore[reportUnknownVariableType]
        if (
            isinstance(entry, dict)
            and entry.get("kty") == "RSA"
            and isinstance(entry.get("kid"), str)
        ):  # pyright: ignore[reportUnknownMemberType]
            keys[entry["kid"]] = RSAAlgorithm.from_jwk(json.dumps(entry))  # pyright: ignore[reportUnknownArgumentType]
    return keys


class AppleJwks:
    """Apple's JWKS, cached; refetched on an unknown `kid` at most once a minute."""

    def __init__(
        self,
        now: Callable[[], datetime],
        *,
        url: str = APPLE_JWKS_URL,
        fetch: Callable[[str], Any] | None = None,
    ) -> None:
        self._now = now
        self._url = url
        self._fetch = fetch or self._http_get
        self._keys: dict[str, Any] = {}
        self._fetched_at: datetime | None = None
        self._lock = asyncio.Lock()

    @staticmethod
    async def _http_get(url: str) -> Mapping[str, object]:
        async with httpx2.AsyncClient(timeout=5.0) as client:
            response = await client.get(url)
            response.raise_for_status()
            data: Mapping[str, object] = response.json()
            return data

    async def key(self, kid: str) -> Any:
        now = self._now()
        stale = self._fetched_at is None or now - self._fetched_at > CACHE_FOR
        if kid in self._keys and not stale:
            return self._keys[kid]
        async with self._lock:
            may_fetch = self._fetched_at is None or now - self._fetched_at >= REFETCH_AT_MOST_EVERY
            if (kid not in self._keys or stale) and may_fetch:
                document = await self._fetch(self._url)
                self._keys = keys_from_jwks(document)
                self._fetched_at = now
        return self._keys.get(kid)


class AppleIdentityTokenVerifier:
    def __init__(self, keys: KeySource) -> None:
        self._keys = keys

    async def verify(self, identity_token: str, audiences: frozenset[str]) -> Mapping[str, object]:
        if not audiences:
            raise InvalidCredentialsError("no audience configured")
        try:
            header = jwt.get_unverified_header(identity_token)
        except jwt.PyJWTError:
            raise InvalidCredentialsError("identity token is not a JWT") from None
        if header.get("alg") != "RS256":
            raise InvalidCredentialsError("identity token algorithm must be RS256")
        kid = header.get("kid")
        key = await self._keys.key(kid) if isinstance(kid, str) else None
        if key is None:
            raise InvalidCredentialsError("identity token key is not one of Apple's")
        try:
            claims: dict[str, object] = jwt.decode(
                identity_token,
                key=key,
                algorithms=["RS256"],
                audience=sorted(audiences),
                issuer=APPLE_ISSUER,
                # exp/iat are checked by the domain against the injected clock.
                options={"verify_exp": False, "verify_iat": False, "verify_nbf": False,
                         "require": ["iss", "aud", "sub", "exp", "iat"]},
            )  # fmt: skip
        except jwt.PyJWTError as exc:
            raise InvalidCredentialsError(
                f"identity token rejected: {type(exc).__name__}"
            ) from None
        return claims
