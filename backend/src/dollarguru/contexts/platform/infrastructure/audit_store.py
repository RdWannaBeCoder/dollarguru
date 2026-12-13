"""SQL implementation of AuditStore. The database computes the chain (migration 0001_core)."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.domain.audit import AuditEntry, ChainRow

_APPEND = text(
    "INSERT INTO audit_log (household_id, actor, action, target_kind, target_id, before_hash, "
    "after_hash, meta, row_hash) VALUES (app_household(), :actor, :action, :target_kind, "
    ":target_id, :before_hash, :after_hash, CAST(:meta AS jsonb), '') RETURNING id"
)
_CHAIN = text(
    "SELECT a.id, a.prev_hash, a.row_hash, audit_row_hash(a) AS recomputed FROM audit_log a "
    "WHERE a.household_id IS NOT DISTINCT FROM app_household() ORDER BY a.id"
)


class SqlAuditStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def append(self, entry: AuditEntry) -> int:
        result = await self._session.execute(
            _APPEND,
            {
                "actor": entry.actor,
                "action": entry.action,
                "target_kind": entry.target_kind,
                "target_id": entry.target_id,
                "before_hash": entry.before_hash,
                "after_hash": entry.after_hash,
                "meta": entry.meta_json(),
            },
        )
        return int(result.scalar_one())

    async def chain(self) -> list[ChainRow]:
        rows = (await self._session.execute(_CHAIN)).all()
        return [ChainRow(r.id, r.prev_hash, r.row_hash, r.recomputed) for r in rows]
