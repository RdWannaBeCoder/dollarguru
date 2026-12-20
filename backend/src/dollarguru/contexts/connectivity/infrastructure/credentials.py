"""Connection credentials, encrypted in `connection_credential` (docs/specs/M1.1.md §3.3).

Only the dg_cred role can reach the table, and only process wiring (`entrypoints/`) opens a
dg_cred pool, so the API process and an injection bug in it cannot read a provider token. The
secret is sealed with the household's `credential` data key, bound to its connection row.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.application.keys import HouseholdKeys, KeyPurpose, row_aad
from dollarguru.core.ids import HouseholdId
from dollarguru.core.secrets import SecretValue
from dollarguru.db.engine import SessionFactory
from dollarguru.db.session import household_scope

_GET = text("SELECT key_version, secret_enc FROM connection_credential WHERE connection_id = :conn")
_PUT = text(
    "INSERT INTO connection_credential (connection_id, household_id, key_version, secret_enc) "
    "VALUES (:conn, app_household(), :version, :secret) ON CONFLICT (connection_id) DO UPDATE "
    "SET key_version = EXCLUDED.key_version, secret_enc = EXCLUDED.secret_enc, rotated_at = now()"
)
_DELETE = text("DELETE FROM connection_credential WHERE connection_id = :conn")


def _aad(household_id: UUID, connection_id: UUID) -> bytes:
    return row_aad("connection_credential", household_id, connection_id)


class CredentialStore:
    """Reads, writes and deletes credentials on the dg_cred pool given at construction."""

    def __init__(
        self, sessions: SessionFactory, keys_for: Callable[[AsyncSession], HouseholdKeys]
    ) -> None:
        self._sessions = sessions
        self._keys_for = keys_for

    async def read(self, household_id: UUID, connection_id: UUID) -> SecretValue | None:
        async with household_scope(self._sessions, HouseholdId(household_id)) as session:
            row = (await session.execute(_GET, {"conn": connection_id})).first()
            if row is None:
                return None
            plain = await self._keys_for(session).open(
                KeyPurpose.CREDENTIAL,
                int(row.key_version),
                bytes(row.secret_enc),
                _aad(household_id, connection_id),
            )
        return SecretValue(plain.decode())

    async def write(self, household_id: UUID, connection_id: UUID, secret: SecretValue) -> None:
        async with household_scope(self._sessions, HouseholdId(household_id)) as session:
            cipher = await self._keys_for(session).cipher(KeyPurpose.CREDENTIAL)
            sealed = cipher.seal(secret.reveal().encode(), _aad(household_id, connection_id))
            await session.execute(
                _PUT, {"conn": connection_id, "version": cipher.version, "secret": sealed}
            )

    async def forget(self, household_id: UUID, connection_id: UUID) -> bool:
        async with household_scope(self._sessions, HouseholdId(household_id)) as session:
            result = await session.execute(_DELETE, {"conn": connection_id})
            return int(getattr(result, "rowcount", 0)) == 1


class NoCredentials:
    """For adapters that need none (fixture, file import) and for tests."""

    async def read(self, household_id: UUID, connection_id: UUID) -> SecretValue | None:
        del household_id, connection_id
        return None
