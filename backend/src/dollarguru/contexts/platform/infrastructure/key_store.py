"""SQL for `data_key` (docs/specs/M1.1.md §3.2), on the caller's household-scoped session.

The household is the session's (`app_household()`), so a store can only ever see or create the
keys of the household its scope was opened for. Works on dg_app and on dg_cred.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.application.keys import KeyPurpose, StoredKey

_HOUSEHOLD = text("SELECT app_household()")
_LATEST = text(
    "SELECT household_id, purpose, version, kek_version, wrapped FROM data_key "
    "WHERE purpose = :purpose AND retired_at IS NULL ORDER BY version DESC LIMIT 1"
)
_GET = text(
    "SELECT household_id, purpose, version, kek_version, wrapped FROM data_key "
    "WHERE purpose = :purpose AND version = :version"
)
_INSERT = text(
    "INSERT INTO data_key (household_id, purpose, version, kek_version, wrapped) "
    "VALUES (app_household(), :purpose, :version, :kek_version, :wrapped) "
    "ON CONFLICT DO NOTHING"
)


class SqlDataKeyStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def household(self) -> UUID:
        value = (await self._session.execute(_HOUSEHOLD)).scalar_one()
        if value is None:
            raise RuntimeError("data keys need a household scope")
        return UUID(str(value))

    async def latest(self, purpose: KeyPurpose) -> StoredKey | None:
        row = (await self._session.execute(_LATEST, {"purpose": purpose.value})).first()
        return _key(row) if row is not None else None

    async def get(self, purpose: KeyPurpose, version: int) -> StoredKey | None:
        row = (
            await self._session.execute(_GET, {"purpose": purpose.value, "version": version})
        ).first()
        return _key(row) if row is not None else None

    async def insert(self, key: StoredKey) -> bool:
        if key.household_id != await self.household():
            raise RuntimeError("a data key can only be created in its own household's scope")
        result = await self._session.execute(
            _INSERT,
            {
                "purpose": key.purpose.value,
                "version": key.version,
                "kek_version": key.kek_version,
                "wrapped": key.wrapped,
            },
        )
        return bool(getattr(result, "rowcount", 0))


def _key(row: object) -> StoredKey:
    household_id, purpose, version, kek_version, wrapped = row  # type: ignore[misc]
    return StoredKey(
        UUID(str(household_id)), KeyPurpose(purpose), int(version), int(kek_version), bytes(wrapped)
    )
