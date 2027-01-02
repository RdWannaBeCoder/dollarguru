"""SQL for the identity tables, run as dg_app inside a user or household scope (RLS applies)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.identity.application.context import Tx
from dollarguru.contexts.identity.application.ports import (
    ConsentView,
    DeviceView,
    HouseholdView,
    MembershipView,
    NewDevice,
    NewPasskey,
    NewSession,
    PasskeyView,
    PersonView,
    Recorder,
    UserView,
)
from dollarguru.contexts.identity.domain.attest import KeyKind
from dollarguru.contexts.identity.domain.errors import NotFoundError
from dollarguru.contexts.identity.domain.household import ConsentKind, Relationship
from dollarguru.contexts.identity.domain.roles import Role
from dollarguru.contexts.identity.infrastructure.people import SqlPeopleRepository
from dollarguru.core.ids import HouseholdId, UserId
from dollarguru.db.engine import SessionFactory
from dollarguru.db.session import household_scope, user_scope

_PERSON_SELECT = (
    "SELECT id, display_name, birth_date, relationship, is_tax_filer, user_id, left_at FROM person"
)
# Consents for one file (Claude reading a statement, M1.2 §3.8) belong to that import and are not
# settings: neither this context nor the installed apps know that kind.
_CONSENT_SELECT = (
    "SELECT id, person_id, kind, granted_at, revoked_at FROM consent "
    "WHERE kind <> 'llm_document_extraction'"
)
_PASSKEY_SELECT = "SELECT id, name, created_at, last_used_at, backed_up FROM webauthn_credential"


def _q(sql: str) -> Any:
    return text(sql)


def _person(r: Any) -> PersonView:
    return PersonView(
        r.id, r.display_name, r.birth_date, Relationship(r.relationship), r.is_tax_filer,
        r.user_id, r.left_at,
    )  # fmt: skip


def _consent(r: Any) -> ConsentView:
    return ConsentView(r.id, r.person_id, ConsentKind(r.kind), r.granted_at, r.revoked_at)


def _passkey(r: Any) -> PasskeyView:
    return PasskeyView(r.id, r.name, r.created_at, r.last_used_at, r.backed_up)


class SqlIdentityRepository(SqlPeopleRepository):
    async def _one(self, sql: str, **params: object) -> Any:
        return (await self._s.execute(_q(sql), params)).first()

    async def _all(self, sql: str, **params: object) -> list[Any]:
        return list((await self._s.execute(_q(sql), params)).all())

    async def _count(self, sql: str, **params: object) -> int:
        return len((await self._s.execute(_q(sql), params)).all())

    # ───────────── users

    async def create_user(
        self,
        *,
        id: UUID,
        apple_sub: str,
        email: str | None,
        display_name: str | None,
        now: datetime,
    ) -> bool:
        row = await self._one(
            "INSERT INTO app_user (id, apple_sub, email, display_name, created_at) "
            "VALUES (:id, :sub, :email, :name, :now) "
            "ON CONFLICT (apple_sub) DO NOTHING RETURNING id",
            id=id, sub=apple_sub, email=email, name=display_name, now=now,
        )  # fmt: skip
        return row is not None

    async def user(self, user_id: UUID) -> UserView:
        r = await self._one(
            "SELECT id, email, display_name, locale FROM app_user WHERE id = :id", id=user_id
        )
        if r is None:
            raise NotFoundError("no such user")
        return UserView(r.id, r.email, r.display_name, r.locale)

    async def fill_user_profile(
        self, user_id: UUID, *, email: str | None, display_name: str | None
    ) -> None:
        await self._s.execute(
            _q("UPDATE app_user SET email = COALESCE(email, CAST(:email AS text)), "
               "display_name = COALESCE(display_name, CAST(:name AS text)) WHERE id = :id "
               "AND ((email IS NULL AND CAST(:email AS text) IS NOT NULL) "
               "OR (display_name IS NULL AND CAST(:name AS text) IS NOT NULL))"),
            {"id": user_id, "email": email, "name": display_name},
        )  # fmt: skip

    # ───────────── devices and sessions

    async def add_device(self, device: NewDevice) -> None:
        await self._s.execute(
            _q("INSERT INTO auth_device (id, user_id, key_id, public_key, key_kind, sign_count, "
               "name, platform, created_at, last_seen_at) VALUES (:id, :user, :key_id, :pk, "
               "CAST(:kind AS device_key_kind), :count, :name, :platform, :now, :now)"),
            {"id": device.id, "user": device.user_id, "key_id": device.key_id,
             "pk": device.public_key, "kind": device.key_kind.value, "count": device.sign_count,
             "name": device.name, "platform": device.platform, "now": device.now},
        )  # fmt: skip

    async def devices(self) -> list[DeviceView]:
        rows = await self._all(
            "SELECT id, name, platform, key_kind::text AS key_kind, created_at, last_seen_at, "
            "revoked_at FROM auth_device ORDER BY created_at"
        )
        return [
            DeviceView(r.id, r.name, r.platform, KeyKind(r.key_kind), r.created_at,
                       r.last_seen_at, r.revoked_at)
            for r in rows
        ]  # fmt: skip

    async def revoke_device(self, device_id: UUID, *, reason: str, now: datetime) -> bool:
        row = await self._one(
            "UPDATE auth_device SET revoked_at = :now, revoke_reason = :reason "
            "WHERE id = :id AND revoked_at IS NULL RETURNING id",
            id=device_id, now=now, reason=reason,
        )  # fmt: skip
        await self._s.execute(
            _q("UPDATE auth_session SET revoked_at = :now, revoke_reason = :reason "
               "WHERE device_id = :id AND revoked_at IS NULL"),
            {"id": device_id, "now": now, "reason": reason},
        )  # fmt: skip
        return row is not None

    async def advance_device_counter(self, device_id: UUID, counter: int, now: datetime) -> bool:
        row = await self._one(
            "UPDATE auth_device SET sign_count = :c, last_seen_at = :now "
            "WHERE id = :id AND sign_count < :c AND revoked_at IS NULL RETURNING id",
            id=device_id, c=counter, now=now,
        )  # fmt: skip
        return row is not None

    async def add_session(self, session: NewSession) -> None:
        await self._s.execute(
            _q("INSERT INTO auth_session (id, user_id, kind, device_id, household_id, family_id, "
               "parent_id, access_hash, access_expires_at, refresh_hash, refresh_expires_at, "
               "absolute_expires_at, step_up_at, passkey_at, created_at, last_seen_at) "
               "VALUES (:id, :user, CAST(:kind AS auth_session_kind), :device, :household, "
               ":family, :parent, :ah, :aexp, :rh, :rexp, :abs, :step, :pk, :now, :now)"),
            {"id": session.id, "user": session.user_id, "kind": session.kind,
             "device": session.device_id, "household": session.household_id,
             "family": session.family_id, "parent": session.parent_id,
             "ah": session.access_hash, "aexp": session.access_expires_at,
             "rh": session.refresh_hash, "rexp": session.refresh_expires_at,
             "abs": session.absolute_expires_at, "step": session.step_up_at,
             "pk": session.passkey_at, "now": session.now},
        )  # fmt: skip

    async def lock_session(self, session_id: UUID) -> tuple[datetime | None, datetime | None]:
        r = await self._one(
            "SELECT rotated_at, revoked_at FROM auth_session WHERE id = :id FOR UPDATE",
            id=session_id,
        )
        if r is None:
            raise NotFoundError("no such session")
        return r.rotated_at, r.revoked_at

    async def mark_rotated(self, session_id: UUID, now: datetime) -> None:
        await self._s.execute(
            _q("UPDATE auth_session SET rotated_at = :now WHERE id = :id"),
            {"id": session_id, "now": now},
        )

    async def revoke_session(self, session_id: UUID, *, reason: str, now: datetime) -> None:
        await self._s.execute(
            _q("UPDATE auth_session SET revoked_at = :now, revoke_reason = :reason "
               "WHERE id = :id AND revoked_at IS NULL"),
            {"id": session_id, "now": now, "reason": reason},
        )  # fmt: skip

    async def revoke_family(self, family_id: UUID, *, reason: str, now: datetime) -> int:
        return await self._count(
            "UPDATE auth_session SET revoked_at = :now, revoke_reason = :reason "
            "WHERE family_id = :family AND revoked_at IS NULL RETURNING id",
            family=family_id, now=now, reason=reason,
        )  # fmt: skip

    async def select_household(self, session_id: UUID, household_id: UUID | None) -> None:
        await self._s.execute(
            _q("UPDATE auth_session SET household_id = :household WHERE id = :id"),
            {"id": session_id, "household": household_id},
        )

    # ───────────── households

    async def memberships(self, user_id: UUID) -> list[MembershipView]:
        rows = await self._all(
            "SELECT m.household_id, h.name, m.role::text AS role FROM membership m "
            "JOIN household h ON h.id = m.household_id WHERE m.user_id = :user "
            "ORDER BY h.created_at, h.id",
            user=user_id,
        )
        return [MembershipView(r.household_id, r.name, Role(r.role)) for r in rows]

    async def create_household(
        self, *, id: UUID, name: str, base_currency: str, home_jurisdiction: str, now: datetime
    ) -> None:
        await self._s.execute(
            _q("INSERT INTO household (id, name, base_currency, home_jurisdiction, created_at) "
               "VALUES (:id, :name, :ccy, :jur, :now)"),
            {"id": id, "name": name, "ccy": base_currency, "jur": home_jurisdiction, "now": now},
        )  # fmt: skip

    async def add_membership(
        self, *, user_id: UUID, household_id: UUID, role: Role, now: datetime
    ) -> None:
        await self._s.execute(
            _q("INSERT INTO membership (user_id, household_id, role, created_at) "
               "VALUES (:user, :household, CAST(:role AS member_role), :now)"),
            {"user": user_id, "household": household_id, "role": role.value, "now": now},
        )  # fmt: skip

    async def household(self) -> HouseholdView:
        r = await self._one(
            "SELECT id, name, base_currency, home_jurisdiction, created_at FROM household "
            "WHERE id = app_household()"
        )
        if r is None:
            raise NotFoundError("no such household")
        return HouseholdView(r.id, r.name, r.base_currency, r.home_jurisdiction, r.created_at)

    async def rename_household(self, name: str) -> None:
        await self._s.execute(
            _q("UPDATE household SET name = :name WHERE id = app_household()"), {"name": name}
        )

    # ───────────── persons

    async def add_person(
        self,
        *,
        id: UUID,
        household_id: UUID,
        display_name: str,
        birth_date: date | None,
        relationship: Relationship,
        is_tax_filer: bool,
        user_id: UUID | None,
    ) -> None:
        await self._s.execute(
            _q("INSERT INTO person (id, household_id, display_name, birth_date, relationship, "
               "is_tax_filer, user_id) VALUES (:id, :hh, :name, :birth, :rel, :filer, :user)"),
            {"id": id, "hh": household_id, "name": display_name, "birth": birth_date,
             "rel": relationship.value, "filer": is_tax_filer, "user": user_id},
        )  # fmt: skip

    async def persons(self) -> list[PersonView]:
        rows = await self._all(
            _PERSON_SELECT + " ORDER BY (relationship = 'self') DESC, display_name, id"
        )
        return [_person(r) for r in rows]

    async def person(self, person_id: UUID) -> PersonView | None:
        r = await self._one(_PERSON_SELECT + " WHERE id = :id", id=person_id)
        return None if r is None else _person(r)

    async def update_person(
        self, person_id: UUID, *, display_name: str, birth_date: date | None, is_tax_filer: bool
    ) -> None:
        await self._s.execute(
            _q("UPDATE person SET display_name = :name, birth_date = :birth, "
               "is_tax_filer = :filer WHERE id = :id"),
            {"id": person_id, "name": display_name, "birth": birth_date, "filer": is_tax_filer},
        )  # fmt: skip

    # ───────────── consents

    async def consents(self) -> list[ConsentView]:
        rows = await self._all(_CONSENT_SELECT + " ORDER BY granted_at, id")
        return [_consent(r) for r in rows]

    async def consent(self, consent_id: UUID) -> ConsentView | None:
        r = await self._one(_CONSENT_SELECT + " AND id = :id", id=consent_id)
        return None if r is None else _consent(r)

    async def add_consent(
        self,
        *,
        id: UUID,
        household_id: UUID,
        person_id: UUID | None,
        kind: ConsentKind,
        now: datetime,
    ) -> None:
        await self._s.execute(
            _q("INSERT INTO consent (id, household_id, person_id, kind, granted_at) "
               "VALUES (:id, :hh, :person, :kind, :now)"),
            {"id": id, "hh": household_id, "person": person_id, "kind": kind.value, "now": now},
        )  # fmt: skip

    async def revoke_consent(self, consent_id: UUID, now: datetime) -> bool:
        row = await self._one(
            "UPDATE consent SET revoked_at = :now WHERE id = :id AND revoked_at IS NULL "
            "RETURNING id",
            id=consent_id, now=now,
        )  # fmt: skip
        return row is not None

    # ───────────── passkeys

    async def passkeys(self) -> list[PasskeyView]:
        rows = await self._all(_PASSKEY_SELECT + " WHERE revoked_at IS NULL ORDER BY created_at")
        return [_passkey(r) for r in rows]

    async def passkey_credential_ids(self) -> list[bytes]:
        rows = await self._all(
            "SELECT credential_id FROM webauthn_credential WHERE revoked_at IS NULL"
        )
        return [bytes(r.credential_id) for r in rows]

    async def add_passkey(self, passkey: NewPasskey) -> None:
        await self._s.execute(
            _q("INSERT INTO webauthn_credential (id, user_id, credential_id, public_key, "
               "sign_count, transports, aaguid, backed_up, name, created_at) VALUES (:id, :user, "
               ":cid, :pk, :count, :transports, :aaguid, :backed_up, :name, :now)"),
            {"id": passkey.id, "user": passkey.user_id, "cid": passkey.credential_id,
             "pk": passkey.public_key, "count": passkey.sign_count,
             "transports": list(passkey.transports), "aaguid": passkey.aaguid,
             "backed_up": passkey.backed_up, "name": passkey.name, "now": passkey.now},
        )  # fmt: skip

    async def use_passkey(self, passkey_id: UUID, sign_count: int, now: datetime) -> None:
        await self._s.execute(
            _q("UPDATE webauthn_credential SET sign_count = :count, last_used_at = :now "
               "WHERE id = :id"),
            {"id": passkey_id, "count": sign_count, "now": now},
        )  # fmt: skip

    async def mark_passkey_step_up(self, session_id: UUID, now: datetime) -> None:
        await self._s.execute(
            _q("UPDATE auth_session SET step_up_at = :now, passkey_at = :now "
               "WHERE id = :id AND kind = 'console' AND revoked_at IS NULL"),
            {"id": session_id, "now": now},
        )  # fmt: skip

    async def is_operator(self, user_id: UUID) -> bool:
        """RLS lets a login read only its own grant (operator_grant, M0.8)."""
        row = await self._one(
            "SELECT 1 AS ok FROM operator_grant WHERE user_id = :id AND revoked_at IS NULL",
            id=user_id,
        )
        return row is not None

    async def revoke_passkey(self, passkey_id: UUID, *, reason: str, now: datetime) -> bool:
        row = await self._one(
            "UPDATE webauthn_credential SET revoked_at = :now, revoke_reason = :reason "
            "WHERE id = :id AND revoked_at IS NULL RETURNING id",
            id=passkey_id, now=now, reason=reason,
        )  # fmt: skip
        return row is not None


type RecorderFactory = Callable[[AsyncSession], Recorder]


def tx_for(session: AsyncSession, recorder: RecorderFactory) -> Tx:
    return Tx(SqlIdentityRepository(session), recorder(session))


class SqlScopes:
    """Opens dg_app transactions for the identity services."""

    def __init__(self, factory: SessionFactory, recorder: RecorderFactory) -> None:
        self._factory = factory
        self._recorder = recorder

    @asynccontextmanager
    async def user(self, user_id: UUID) -> AsyncIterator[Tx]:
        async with user_scope(self._factory, UserId(user_id)) as session:
            yield tx_for(session, self._recorder)

    @asynccontextmanager
    async def household(self, household_id: UUID, user_id: UUID) -> AsyncIterator[Tx]:
        async with household_scope(
            self._factory, HouseholdId(household_id), user_id=UserId(user_id)
        ) as session:
            yield tx_for(session, self._recorder)
