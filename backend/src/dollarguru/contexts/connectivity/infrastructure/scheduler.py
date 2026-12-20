"""Which connections are due for a scheduled sync (spec §3.11), on the dg_sched role.

dg_sched can read five columns of `connection` across households (id, household_id,
next_sync_at, status, adapter) and nothing else: no names, tokens or financial data.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

DUE_LIMIT = 500

# Connections waiting for the user (needs_reauth) or switched off (disabled) are never
# scheduled; NULL next_sync_at means "never synced by the scheduler yet". Statement-import
# routes have no schedule: a commit starts their sync (M1.2 §3.7).
_DUE = text(
    "SELECT id, household_id FROM connection "
    "WHERE status IN ('healthy', 'degraded', 'broken') AND adapter <> 'file' "
    "AND (next_sync_at IS NULL OR next_sync_at <= :now) "
    "ORDER BY next_sync_at NULLS FIRST, id LIMIT :limit"
)


async def due_connections(
    session: AsyncSession, now: datetime, limit: int = DUE_LIMIT
) -> list[tuple[UUID, UUID]]:
    """(household_id, connection_id) of every due connection, oldest first."""
    rows = (await session.execute(_DUE, {"now": now, "limit": limit})).all()
    return [(r.household_id, r.id) for r in rows]
