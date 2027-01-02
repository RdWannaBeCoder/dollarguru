"""Who sees an account, and who owns it (FR-080, FR-081; docs/specs/M1.12.md §3.1, §4.2).

Each owner who can sign in picks a level for their own accounts and the strictest one applies,
so nobody can open a joint account alone. Nobody, whatever their role, decides about an account
of someone else. The database derives the level in force from the owners' choices and bumps the
household's sharing epoch, which makes every phone load again.
"""

from __future__ import annotations

from collections.abc import Sequence, Set
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.ledger.application.accounts import (
    LEVELS,
    ConflictError,
    InvalidInputError,
    LedgerError,
    NotFoundError,
)
from dollarguru.contexts.ledger.application.desk import Desk, DeskStore, log
from dollarguru.contexts.ledger.application.manual import check_shares


class NotYoursError(LedgerError):
    code = "not_yours"
    status = 403


@dataclass(frozen=True, slots=True)
class Owner:
    person_id: UUID
    share_bps: int
    signs_in: bool


@dataclass(frozen=True, slots=True)
class AccountSharing:
    account_id: UUID
    level: str  # in force: the strictest choice of its owners
    mine: str | None  # this person's own choice; None when they don't own it
    owners: tuple[Owner, ...]

    def owners_editable(self, *, manages: bool) -> bool:
        """An account without an owner who signs in (a child's) is the household's to assign."""
        return self.mine is not None or (manages and not any(o.signs_in for o in self.owners))


class SharingStore(DeskStore, Protocol):
    async def sharing(self, account_id: UUID | None = None) -> list[AccountSharing]:
        """The accounts this person sees, or one of them."""
        ...

    async def person_ids(self) -> Set[UUID]: ...
    async def new_account_level(self) -> str:
        """How an account this person adds starts."""
        ...

    async def set_my_level(self, account_id: UUID, level: str) -> None: ...
    async def set_owners(
        self, account_id: UUID, owners: Sequence[tuple[UUID, int]], new_level: str
    ) -> None:
        """Exactly these owners. Those who stay keep their choice; new ones start at
        `new_level`, or Shared when they can't sign in."""
        ...


async def _one(store: SharingStore, account_id: UUID) -> AccountSharing:
    found = await store.sharing(account_id)
    if not found:
        raise NotFoundError("no such account")
    return found[0]


async def set_level[S: SharingStore](desk: Desk[S], account_id: UUID, level: str) -> AccountSharing:
    """This person's choice for an account they own."""
    if level not in LEVELS:
        raise InvalidInputError("who sees an account is shared, balance_only or private")
    await desk.store.lock_ledger()
    old = await _one(desk.store, account_id)
    if old.mine is None:
        raise NotYoursError("only an owner of this account can change who sees it")
    await desk.store.set_my_level(account_id, level)
    return await _done(desk, account_id, "set_visibility", {"visibility": level})


async def set_owners[S: SharingStore](
    desk: Desk[S], account_id: UUID, owners: Sequence[tuple[UUID, int]], *, manages: bool
) -> AccountSharing:
    """Replace the owners and their shares. An added owner sees all of the account."""
    await desk.store.lock_ledger()
    old = await _one(desk.store, account_id)
    if not old.owners_editable(manages=manages):
        raise NotYoursError("only an owner of this account can change who owns it")
    check_shares(owners, await desk.store.person_ids())
    me, staying = await desk.store.me(), {p for p, _ in owners}
    leaving = {o.person_id for o in old.owners if o.signs_in} - staying
    if leaving - {me}:
        raise ConflictError("only they can remove themselves: this owner signs in")
    if me in leaving and old.level != "shared":
        # It would open up, or vanish from view, as a side effect.
        raise ConflictError("share this account with everyone before you give it up")
    await desk.store.set_owners(account_id, owners, old.level)
    return await _done(desk, account_id, "set_owners", {"owners": len(owners)})


async def _done[S: SharingStore](
    desk: Desk[S], account_id: UUID, action: str, detail: dict[str, object]
) -> AccountSharing:
    now = await _one(desk.store, account_id)
    await log(
        desk, desk.ids.new(), action, {"account_id": str(account_id), **detail},
        target=("account", account_id),
    )  # fmt: skip
    # What a transfer is called and where someone's own rules act depend on who sees what.
    await desk.reclassify()
    return now
