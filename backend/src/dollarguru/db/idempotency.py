"""Idempotency-Key replay for POST routes (docs/02 §5; M0.4).

The key is stored in the same transaction as the change, so a retried request either sees the
first response or runs once. Keys are per login and expire after a day. Never use this for a
response that contains a secret (auth tokens): the stored response is plain JSON.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

KEY_TTL = timedelta(hours=24)
MIN_KEY, MAX_KEY = 8, 200

_GET = text(
    "SELECT request_hash, status_code, response FROM idempotency_key "
    "WHERE user_id = :user AND key = :key AND expires_at > :now"
)
_DELETE_EXPIRED = text(
    "DELETE FROM idempotency_key WHERE user_id = :user AND key = :key AND expires_at <= :now"
)
_PUT = text(
    "INSERT INTO idempotency_key (user_id, key, request_hash, status_code, response, created_at, "
    "expires_at) VALUES (:user, :key, :hash, :status, CAST(:response AS jsonb), :now, :expires)"
)


class IdempotencyKeyMismatchError(ValueError):
    """The key was used before for a different request."""


class IdempotencyKeyInvalidError(ValueError):
    """The key is too short or too long."""


@dataclass(frozen=True, slots=True)
class Replay:
    status_code: int
    body: object


def _json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def request_hash(method: str, path: str, body: Mapping[str, object] | None) -> bytes:
    """Fingerprint of a request whose body is already JSON-safe (pydantic `mode="json"`)."""
    return hashlib.sha256(_json({"m": method, "p": path, "b": dict(body or {})}).encode()).digest()


async def run_once(
    session: AsyncSession,
    *,
    user_id: UUID,
    key: str | None,
    fingerprint: bytes,
    now: datetime,
    status_code: int,
    handler: Callable[[], Awaitable[object]],
) -> Replay:
    """Run `handler` once per (user, key). Without a key, just run it."""
    if key is None:
        return Replay(status_code, await handler())
    if not MIN_KEY <= len(key) <= MAX_KEY:
        raise IdempotencyKeyInvalidError(
            f"Idempotency-Key must be {MIN_KEY} to {MAX_KEY} characters"
        )
    params = {"user": user_id, "key": key, "now": now}
    row = (await session.execute(_GET, params)).first()
    if row is not None:
        if bytes(row.request_hash) != fingerprint:
            raise IdempotencyKeyMismatchError("Idempotency-Key was used for a different request")
        return Replay(int(row.status_code), row.response)
    await session.execute(_DELETE_EXPIRED, params)
    body = await handler()  # JSON-safe (pydantic `mode="json"`)
    # Round-trip through JSON so the replayed body is exactly what the first client saw.
    stored = json.loads(_json(body))
    await session.execute(
        _PUT,
        {
            **params,
            "hash": fingerprint,
            "status": status_code,
            "response": json.dumps(stored),
            "expires": now + KEY_TTL,
        },
    )
    return Replay(status_code, stored)
