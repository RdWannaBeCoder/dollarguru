"""Operator (staff) grants, written only by the owner role from the CLI (docs/specs/M0.8.md §3.2).

No web route reaches this module: a console bug cannot make anyone an operator. Each change is
audited on the system chain in the same transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_AUDIT = text(
    "INSERT INTO audit_log (household_id, actor, action, target_kind, target_id, meta) "
    "VALUES (NULL, :actor, :action, 'app_user', :target, CAST(:meta AS jsonb))"
)


@dataclass(frozen=True, slots=True)
class OperatorGrant:
    user_id: UUID
    granted_at: datetime
    granted_by: str
    note: str | None
    revoked_at: datetime | None


async def grant(
    session: AsyncSession, *, user_id: UUID, by: str, note: str | None, now: datetime
) -> bool:
    """Grant (or re-grant after a revoke). False when the user already holds an active grant."""
    exists = (
        await session.execute(text("SELECT 1 FROM app_user WHERE id = :id"), {"id": user_id})
    ).first()
    if exists is None:
        raise LookupError("no such user")
    row = (
        await session.execute(
            text(
                "INSERT INTO operator_grant (user_id, granted_at, granted_by, note) "
                "VALUES (:id, :now, :by, :note) "
                "ON CONFLICT (user_id) DO UPDATE SET granted_at = :now, granted_by = :by, "
                "note = :note, revoked_at = NULL WHERE operator_grant.revoked_at IS NOT NULL "
                "RETURNING user_id"
            ),
            {"id": user_id, "now": now, "by": by, "note": note},
        )
    ).first()
    if row is None:
        return False
    await session.execute(
        _AUDIT,
        {"actor": by, "action": "ops.operator_granted", "target": str(user_id), "meta": "{}"},
    )
    return True


async def revoke(session: AsyncSession, *, user_id: UUID, by: str, now: datetime) -> bool:
    row = (
        await session.execute(
            text(
                "UPDATE operator_grant SET revoked_at = :now "
                "WHERE user_id = :id AND revoked_at IS NULL RETURNING user_id"
            ),
            {"id": user_id, "now": now},
        )
    ).first()
    if row is None:
        return False
    await session.execute(
        _AUDIT,
        {"actor": by, "action": "ops.operator_revoked", "target": str(user_id), "meta": "{}"},
    )
    return True


async def list_grants(session: AsyncSession) -> list[OperatorGrant]:
    rows = await session.execute(
        text(
            "SELECT user_id, granted_at, granted_by, note, revoked_at FROM operator_grant "
            "ORDER BY granted_at"
        )
    )
    return [
        OperatorGrant(r.user_id, r.granted_at, r.granted_by, r.note, r.revoked_at) for r in rows
    ]
