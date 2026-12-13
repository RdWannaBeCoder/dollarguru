"""Transactional outbox writer (ADR-005).

`emit` writes the event in the caller's transaction, so the event exists exactly when the data
change commits. The household comes from the session's scope (`app_household()`), never from
an argument, so an event cannot be filed under another household.
"""

from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.core.hashing import canonical_json

_INSERT = text(
    "INSERT INTO outbox_event (household_id, aggregate, aggregate_id, type, payload) "
    "VALUES (app_household(), :aggregate, :aggregate_id, :type, CAST(:payload AS jsonb)) "
    "RETURNING id"
)


async def emit(
    session: AsyncSession,
    *,
    aggregate: str,
    aggregate_id: UUID | None,
    type: str,
    payload: Mapping[str, object],
) -> int:
    """Write one outbox event in the current transaction and return its id.

    The payload goes through `canonical_json`, so Money and Decimal values become strings.
    """
    result = await session.execute(
        _INSERT,
        {
            "aggregate": aggregate,
            "aggregate_id": aggregate_id,
            "type": type,
            "payload": canonical_json(dict(payload)),
        },
    )
    return int(result.scalar_one())
