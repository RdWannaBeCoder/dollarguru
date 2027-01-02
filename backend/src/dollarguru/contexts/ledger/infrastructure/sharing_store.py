"""SQL behind who sees and owns an account (docs/specs/M1.12.md §3.1). The level in force is
derived by the database (0016_sharing); row policies leave out what this person can't see."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.types import Uuid

from dollarguru.contexts.ledger.application.sharing import AccountSharing, Owner
from dollarguru.contexts.ledger.infrastructure.search_store import SqlSearchStore

_SHARING = text(
    "SELECT a.id, a.visibility::text AS level, o.person_id, o.share_bps, "
    "p.user_id IS NOT NULL AND p.left_at IS NULL AS signs_in, "
    "CASE WHEN o.person_id = app_person() THEN o.visibility::text END AS mine "
    "FROM account a LEFT JOIN account_ownership o ON o.account_id = a.id "
    "LEFT JOIN person p ON p.id = o.person_id "
    "WHERE CAST(:id AS uuid) IS NULL OR a.id = CAST(:id AS uuid) "
    "ORDER BY a.kind, a.name, a.id, o.share_bps DESC, p.display_name, p.id"
)
_PERSONS = text("SELECT id FROM person WHERE household_id = app_household()")
_NEW_LEVEL = text("SELECT app_new_account_level(app_person())::text")
_SET_LEVEL = text(
    "UPDATE account_ownership SET visibility = CAST(:level AS visibility) "
    "WHERE account_id = :id AND person_id = app_person()"
)
# Added and changed before anyone is removed: the account must stay in this person's sight.
_PUT_OWNER = text(
    "INSERT INTO account_ownership (account_id, person_id, household_id, share_bps, visibility) "
    "SELECT :id, p.id, app_household(), :bps, CASE WHEN p.user_id IS NULL THEN 'shared' "
    "ELSE CAST(:level AS visibility) END FROM person p WHERE p.id = :person "
    "ON CONFLICT (account_id, person_id) DO UPDATE SET share_bps = EXCLUDED.share_bps "
    "WHERE account_ownership.share_bps <> EXCLUDED.share_bps"
)
_DROP_OWNERS = text(
    "DELETE FROM account_ownership WHERE account_id = :id AND NOT person_id = ANY (:keep)"
).bindparams(bindparam("keep", type_=ARRAY(Uuid())))


class SqlSharingStore(SqlSearchStore):
    async def sharing(self, account_id: UUID | None = None) -> list[AccountSharing]:
        owners: dict[UUID, list[Owner]] = {}
        levels: dict[UUID, tuple[str, str | None]] = {}
        for r in (await self._s.execute(_SHARING, {"id": account_id})).all():
            mine = levels.get(r.id, (r.level, None))[1]
            levels[r.id] = (r.level, r.mine or mine)
            listed = owners.setdefault(r.id, [])
            if r.person_id is not None:
                listed.append(Owner(r.person_id, r.share_bps, r.signs_in))
        return [
            AccountSharing(a, level, mine, tuple(owners[a])) for a, (level, mine) in levels.items()
        ]

    async def person_ids(self) -> set[UUID]:
        return set((await self._s.execute(_PERSONS)).scalars())

    async def new_account_level(self) -> str:
        return str((await self._s.execute(_NEW_LEVEL)).scalar_one())

    async def set_my_level(self, account_id: UUID, level: str) -> None:
        await self._s.execute(_SET_LEVEL, {"id": account_id, "level": level})

    async def set_owners(
        self, account_id: UUID, owners: Sequence[tuple[UUID, int]], new_level: str
    ) -> None:
        for person, bps in owners:
            await self._s.execute(
                _PUT_OWNER, {"id": account_id, "person": person, "bps": bps, "level": new_level}
            )
        await self._s.execute(_DROP_OWNERS, {"id": account_id, "keep": [p for p, _ in owners]})
