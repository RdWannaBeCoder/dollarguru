"""The dg_auth side of sign-in (docs/specs/M0.4.md §4.3).

This is the only module that uses the dg_auth engine. Every query answers one narrow question
asked before a user is known; dg_auth's grants are column-limited and reach no financial table.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dollarguru.contexts.identity.application.ports import (
    Challenge,
    CodeRef,
    PasskeyRow,
    RefreshRow,
    ResolvedSession,
    UserRef,
)
from dollarguru.contexts.identity.domain.attest import KeyKind
from dollarguru.contexts.identity.domain.roles import Role

_ISSUE = text(
    "INSERT INTO auth_challenge (id, purpose, challenge_hash, binding_hash, user_id, created_at, "
    "expires_at) VALUES (:id, CAST(:purpose AS auth_challenge_purpose), :hash, :binding, :user, "
    ":now, :expires)"
)
_CONSUME = text(
    "UPDATE auth_challenge SET consumed_at = :now "
    "WHERE challenge_hash = :hash AND purpose = CAST(:purpose AS auth_challenge_purpose) "
    "AND consumed_at IS NULL AND expires_at > :now "
    "AND binding_hash IS NOT DISTINCT FROM :binding "
    "RETURNING id, purpose::text AS purpose, user_id"
)
_USER_BY_SUB = text("SELECT id, disabled_at FROM app_user WHERE apple_sub = :sub")
_RESOLVE = text(
    "SELECT s.id, s.user_id, s.household_id, s.kind::text AS kind, s.device_id, s.step_up_at, "
    "s.passkey_at, s.last_seen_at, m.role::text AS role "
    "FROM auth_session s "
    "JOIN app_user u ON u.id = s.user_id "
    "LEFT JOIN auth_device d ON d.id = s.device_id "
    "LEFT JOIN membership m ON m.user_id = s.user_id AND m.household_id = s.household_id "
    "WHERE s.access_hash = :hash AND s.kind = CAST(:kind AS auth_session_kind) "
    "AND s.revoked_at IS NULL AND s.rotated_at IS NULL AND s.access_expires_at > :now "
    "AND u.disabled_at IS NULL AND (s.device_id IS NULL OR d.revoked_at IS NULL)"
)
_TOUCH = text("UPDATE auth_session SET last_seen_at = :now WHERE id = :id AND last_seen_at < :now")
_REFRESH = text(
    "SELECT s.id, s.user_id, s.family_id, s.household_id, s.device_id, s.refresh_expires_at, "
    "s.absolute_expires_at, s.rotated_at, s.revoked_at, c.id AS child_id, "
    "(c.revoked_at IS NOT NULL) AS child_revoked, (u.disabled_at IS NOT NULL) AS user_disabled, "
    "d.public_key, d.key_kind::text AS key_kind, d.sign_count, "
    "(d.revoked_at IS NOT NULL) AS device_revoked "
    "FROM auth_session s "
    "JOIN app_user u ON u.id = s.user_id "
    "JOIN auth_device d ON d.id = s.device_id "
    "LEFT JOIN LATERAL (SELECT id, revoked_at FROM auth_session c WHERE c.parent_id = s.id "
    "  ORDER BY c.created_at DESC LIMIT 1) c ON true "
    "WHERE s.refresh_hash = :hash AND s.kind = 'app'"
)
_PASSKEY = text(
    "SELECT id, user_id, credential_id, public_key, sign_count, "
    "(revoked_at IS NOT NULL) AS revoked FROM webauthn_credential WHERE credential_id = :cid"
)
_INVITATION = text(
    "SELECT id, household_id FROM household_invitation WHERE code_hash = :hash "
    "AND closed_at IS NULL AND expires_at > :now "
    "AND (claimed_by IS NULL OR claimed_by = :user)"
)
_PURGE_CHALLENGES = text("DELETE FROM auth_challenge WHERE expires_at < :cutoff")
_PURGE_KEYS = text("DELETE FROM idempotency_key WHERE expires_at < :now")


class SqlAuthLookup:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def issue_challenge(
        self,
        *,
        id: UUID,
        purpose: str,
        challenge_hash: bytes,
        binding_hash: bytes | None,
        user_id: UUID | None,
        now: datetime,
        expires_at: datetime,
    ) -> None:
        async with self._factory() as s, s.begin():
            await s.execute(
                _ISSUE,
                {"id": id, "purpose": purpose, "hash": challenge_hash, "binding": binding_hash,
                 "user": user_id, "now": now, "expires": expires_at},
            )  # fmt: skip

    async def consume_challenge(
        self, *, purpose: str, challenge_hash: bytes, binding_hash: bytes | None, now: datetime
    ) -> Challenge | None:
        async with self._factory() as s, s.begin():
            row = (
                await s.execute(
                    _CONSUME,
                    {
                        "now": now,
                        "hash": challenge_hash,
                        "purpose": purpose,
                        "binding": binding_hash,
                    },
                )
            ).first()
        return None if row is None else Challenge(row.id, row.purpose, row.user_id)

    async def user_by_apple_sub(self, sub: str) -> UserRef | None:
        async with self._factory() as s, s.begin():
            row = (await s.execute(_USER_BY_SUB, {"sub": sub})).first()
        return None if row is None else UserRef(row.id, row.disabled_at is not None)

    async def resolve(
        self, access_hash: bytes, *, kind: str, now: datetime
    ) -> ResolvedSession | None:
        async with self._factory() as s, s.begin():
            row = (
                await s.execute(_RESOLVE, {"hash": access_hash, "kind": kind, "now": now})
            ).first()
        if row is None:
            return None
        return ResolvedSession(
            session_id=row.id,
            user_id=row.user_id,
            household_id=row.household_id,
            role=Role(row.role) if row.role else None,
            kind=row.kind,
            device_id=row.device_id,
            step_up_at=row.step_up_at,
            last_seen_at=row.last_seen_at,
            passkey_at=row.passkey_at,
        )

    async def touch(self, session_id: UUID, now: datetime) -> None:
        async with self._factory() as s, s.begin():
            await s.execute(_TOUCH, {"id": session_id, "now": now})

    async def refresh_row(self, refresh_hash: bytes) -> RefreshRow | None:
        async with self._factory() as s, s.begin():
            r = (await s.execute(_REFRESH, {"hash": refresh_hash})).first()
        if r is None:
            return None
        return RefreshRow(
            session_id=r.id,
            user_id=r.user_id,
            family_id=r.family_id,
            household_id=r.household_id,
            device_id=r.device_id,
            refresh_expires_at=r.refresh_expires_at,
            absolute_expires_at=r.absolute_expires_at,
            rotated_at=r.rotated_at,
            revoked_at=r.revoked_at,
            child_id=r.child_id,
            child_revoked=bool(r.child_revoked),
            user_disabled=bool(r.user_disabled),
            device_public_key=bytes(r.public_key),
            device_key_kind=KeyKind(r.key_kind),
            device_sign_count=int(r.sign_count),
            device_revoked=bool(r.device_revoked),
        )

    async def passkey(self, credential_id: bytes) -> PasskeyRow | None:
        async with self._factory() as s, s.begin():
            r = (await s.execute(_PASSKEY, {"cid": credential_id})).first()
        if r is None:
            return None
        return PasskeyRow(
            r.id,
            r.user_id,
            bytes(r.credential_id),
            bytes(r.public_key),
            int(r.sign_count),
            r.revoked,
        )

    async def invitation_by_code(
        self, code_hash: bytes, *, user_id: UUID, now: datetime
    ) -> CodeRef | None:
        async with self._factory() as s, s.begin():
            r = (
                await s.execute(_INVITATION, {"hash": code_hash, "user": user_id, "now": now})
            ).first()
        return None if r is None else CodeRef(r.id, r.household_id)

    async def purge(self, now: datetime) -> int:
        async with self._factory() as s, s.begin():
            a = await s.execute(_PURGE_CHALLENGES, {"cutoff": now})
            b = await s.execute(_PURGE_KEYS, {"now": now})
        return int(a.rowcount or 0) + int(b.rowcount or 0)  # pyright: ignore[reportAttributeAccessIssue]
