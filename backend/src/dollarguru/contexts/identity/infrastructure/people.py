"""SQL for members and invitations (docs/specs/M1.12.md §4), as dg_app under row-level security."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.identity.application.ports import (
    InvitationRow,
    LeftRow,
    MemberRow,
    NewInvitation,
    WithdrawnConsent,
)
from dollarguru.contexts.identity.domain.household import Relationship
from dollarguru.contexts.identity.domain.roles import Role

_INVITATION = (
    "SELECT id, household_id, household_name, role::text AS role, person_id, display_name, "
    "relationship, invited_by, invited_by_name, created_at, expires_at, claimed_by, claimed_at, "
    "match_number, outcome FROM household_invitation "
)
_ALL = text(
    _INVITATION + "WHERE household_id = app_household() ORDER BY created_at DESC, id LIMIT 50"
)
_ONE = text(_INVITATION + "WHERE household_id = app_household() AND id = :id FOR UPDATE")
_MINE = text(_INVITATION + "WHERE claimed_by = :user ORDER BY claimed_at DESC, id LIMIT 20")
_ADD = text(
    "INSERT INTO household_invitation (id, household_id, household_name, role, person_id, "
    "display_name, relationship, invited_by, invited_by_name, code_hash, created_at, expires_at) "
    "VALUES (:id, :hh, :hh_name, CAST(:role AS member_role), :person, :name, :rel, :by, :by_name, "
    ":hash, :now, :expires)"
)
_CLAIM = text(
    "UPDATE household_invitation SET claimed_by = :user, claimed_at = :now, match_number = :n, "
    "expires_at = :expires WHERE id = :id AND claimed_by IS NULL AND closed_at IS NULL"
)
_CLOSE = text(
    "UPDATE household_invitation SET closed_at = :now, outcome = :outcome, closed_by = :by "
    "WHERE id = :id AND closed_at IS NULL"
)
_MEMBERS = text(
    "SELECT m.user_id, p.id AS person_id, COALESCE(p.display_name, u.display_name, '') AS name, "
    "m.role::text AS role, m.created_at FROM membership m JOIN app_user u ON u.id = m.user_id "
    "LEFT JOIN person p ON p.household_id = m.household_id AND p.user_id = m.user_id "
    "WHERE m.household_id = app_household() ORDER BY m.created_at, m.user_id"
)
_LOCK = text(
    "SELECT user_id, role::text AS role FROM membership WHERE household_id = app_household() "
    "ORDER BY user_id FOR UPDATE"
)
_LEFT = text(
    "SELECT id, display_name, left_at FROM person WHERE household_id = app_household() "
    "AND left_at IS NOT NULL ORDER BY left_at DESC, id"
)


def _row(r: Any) -> InvitationRow:
    return InvitationRow(
        id=r.id,
        household_id=r.household_id,
        household_name=r.household_name,
        role=Role(r.role),
        person_id=r.person_id,
        display_name=r.display_name,
        relationship=Relationship(r.relationship),
        invited_by=r.invited_by,
        invited_by_name=r.invited_by_name,
        created_at=r.created_at,
        expires_at=r.expires_at,
        claimed_by=r.claimed_by,
        claimed_at=r.claimed_at,
        match_number=r.match_number,
        outcome=r.outcome,
    )


class SqlPeopleRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def members(self) -> list[MemberRow]:
        rows = (await self._s.execute(_MEMBERS)).all()
        return [MemberRow(r.user_id, r.person_id, r.name, Role(r.role), r.created_at) for r in rows]

    async def lock_members(self) -> dict[UUID, Role]:
        return {r.user_id: Role(r.role) for r in (await self._s.execute(_LOCK)).all()}

    async def left(self) -> list[LeftRow]:
        rows = (await self._s.execute(_LEFT)).all()
        return [LeftRow(r.id, r.display_name, r.left_at) for r in rows]

    async def set_role(self, user_id: UUID, role: Role) -> None:
        await self._s.execute(
            text(
                "UPDATE membership SET role = CAST(:role AS member_role) "
                "WHERE household_id = app_household() AND user_id = :user"
            ),
            {"user": user_id, "role": role.value},
        )

    async def end_membership(self, user_id: UUID, now: datetime) -> list[WithdrawnConsent]:
        rows = await self._s.execute(
            text("SELECT consent_id, kind, person_id FROM app_end_membership(:user, :now)"),
            {"user": user_id, "now": now},
        )
        return [WithdrawnConsent(r.consent_id, r.kind, r.person_id) for r in rows.all()]

    async def place_of(self, user_id: UUID) -> UUID | None:
        found = await self._s.execute(
            text("SELECT id FROM person WHERE household_id = app_household() AND user_id = :user"),
            {"user": user_id},
        )
        return found.scalar_one_or_none()

    async def take_place(self, person_id: UUID, user_id: UUID) -> None:
        await self._s.execute(
            text("UPDATE person SET user_id = :user, left_at = NULL WHERE id = :id"),
            {"id": person_id, "user": user_id},
        )

    async def household_empty(self) -> bool:
        return bool((await self._s.execute(text("SELECT app_household_empty()"))).scalar())

    async def delete_household(self) -> None:
        await self._s.execute(text("DELETE FROM household WHERE id = app_household()"))

    async def add_invitation(self, new: NewInvitation) -> None:
        r = new.row
        await self._s.execute(
            _ADD,
            {"id": r.id, "hh": r.household_id, "hh_name": r.household_name, "role": r.role.value,
             "person": r.person_id, "name": r.display_name, "rel": r.relationship.value,
             "by": r.invited_by, "by_name": r.invited_by_name, "hash": new.code_hash,
             "now": r.created_at, "expires": r.expires_at},
        )  # fmt: skip

    async def invitations(self) -> list[InvitationRow]:
        return [_row(r) for r in (await self._s.execute(_ALL)).all()]

    async def invitation(self, invitation_id: UUID) -> InvitationRow | None:
        r = (await self._s.execute(_ONE, {"id": invitation_id})).first()
        return None if r is None else _row(r)

    async def my_requests(self, user_id: UUID) -> list[InvitationRow]:
        return [_row(r) for r in (await self._s.execute(_MINE, {"user": user_id})).all()]

    async def claim(
        self,
        invitation_id: UUID,
        *,
        user_id: UUID,
        match_number: str,
        now: datetime,
        expires_at: datetime,
    ) -> None:
        await self._s.execute(
            _CLAIM,
            {
                "id": invitation_id,
                "user": user_id,
                "n": match_number,
                "now": now,
                "expires": expires_at,
            },
        )

    async def close_invitation(
        self, invitation_id: UUID, *, outcome: str, by: UUID, now: datetime
    ) -> None:
        await self._s.execute(
            _CLOSE, {"id": invitation_id, "outcome": outcome, "by": by, "now": now}
        )
