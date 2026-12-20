"""Compaction of the /v1/sync change log (docs/specs/M1.1.md §3.12), on the dg_compact role.

Deletes `sync_change` rows older than the retention window and moves
`sync_epoch.compacted_below` past them, so a cursor from before the horizon gets 410 and
resyncs instead of silently missing changes. dg_compact can delete log rows and move the
horizon, nothing else.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

RETENTION = timedelta(days=30)

# The new horizon is one past the newest xid of an expired row; it never moves backwards.
_HORIZON = text(
    "SELECT (max(change_xid)::text::numeric + 1)::text FROM sync_change WHERE changed_at < :cutoff"
)
_DELETE = text("DELETE FROM sync_change WHERE change_xid < CAST(:horizon AS xid8)")
_MOVE = text(
    "UPDATE sync_epoch SET compacted_below = CAST(:horizon AS xid8) "
    "WHERE compacted_below < CAST(:horizon AS xid8)"
)
_CURRENT = text("SELECT compacted_below::text FROM sync_epoch")


@dataclass(frozen=True, slots=True)
class Compaction:
    deleted: int
    horizon: int


async def compact(session: AsyncSession, now: datetime) -> Compaction:
    found = (await session.execute(_HORIZON, {"cutoff": now - RETENTION})).scalar_one()
    if found is None:
        return Compaction(0, int((await session.execute(_CURRENT)).scalar_one()))
    await session.execute(_MOVE, {"horizon": found})
    horizon = (await session.execute(_CURRENT)).scalar_one()
    result = await session.execute(_DELETE, {"horizon": horizon})
    return Compaction(int(getattr(result, "rowcount", 0)), int(horizon))
