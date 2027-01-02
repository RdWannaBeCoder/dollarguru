"""Who sees and owns each account (docs/specs/M1.12.md §3.1, §6).

Any member decides about the accounts they own, viewers too; an account none of whose owners
can sign in is assigned by whoever holds `sharing.edit`. An account the caller can't see answers
like one that doesn't exist.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import Field

from dollarguru.contexts.identity.domain.roles import Permission, Role, allows
from dollarguru.contexts.ledger.application import sharing
from dollarguru.contexts.ledger.application.desk import Desk
from dollarguru.contexts.ledger.infrastructure.search_store import SqlSearchStore
from dollarguru.contexts.ledger.infrastructure.sharing_store import SqlSharingStore
from dollarguru.entrypoints.http.connectivity import ERRORS, _require
from dollarguru.entrypoints.http.imports import OwnerIn
from dollarguru.entrypoints.http.ledger import Caller, Session, Writer, _In, _Out

router = APIRouter(prefix="/v1", tags=["ledger"])

type Level = Literal["shared", "balance_only", "private"]


class AccountOwnerOut(_Out):
    person_id: UUID
    share_bps: int
    signs_in: bool = Field(description="Has a login, so only they can remove themselves")


class AccountSharingOut(_Out):
    account_id: UUID
    visibility: Level = Field(description="In force: the strictest choice of its owners")
    mine: Level | None = Field(description="Your own choice; null when you don't own the account")
    owners: list[AccountOwnerOut]
    can_edit_owners: bool

    @classmethod
    def of(cls, a: sharing.AccountSharing, *, manages: bool) -> AccountSharingOut:
        return cls(
            account_id=a.account_id,
            visibility=a.level,  # type: ignore[arg-type]
            mine=a.mine,  # type: ignore[arg-type]
            owners=[
                AccountOwnerOut(person_id=o.person_id, share_bps=o.share_bps, signs_in=o.signs_in)
                for o in a.owners
            ],
            can_edit_owners=a.owners_editable(manages=manages),
        )


class AccountSharingList(_Out):
    accounts: list[AccountSharingOut]
    new_accounts: Level = Field(description="How an account you add starts")


class SharingIn(_In):
    visibility: Level


class OwnersIn(_In):
    owners: list[OwnerIn] = Field(min_length=1, max_length=10)


def manages(role: str | None) -> bool:
    return role is not None and allows(Role(role), Permission.SHARING_EDIT)


def sharing_desk(desk: Desk[SqlSearchStore]) -> Desk[SqlSharingStore]:
    """The same desk, with the statements about sharing."""
    return Desk(
        store=SqlSharingStore(desk.store.session),
        audit=desk.audit,
        emit=desk.emit,
        reclassify=desk.reclassify,
        ids=desk.ids,
        actor=desk.actor,
        now=desk.now,
    )


def _reader(principal: Caller, session: Session) -> SqlSharingStore:
    _require(principal, Permission.HOUSEHOLD_READ)
    return SqlSharingStore(session)


type Reader = Annotated[SqlSharingStore, Depends(_reader)]


@router.get("/account-sharing", operation_id="listAccountSharing", responses=ERRORS)
async def list_account_sharing(store: Reader, principal: Caller) -> AccountSharingList:
    """Level, owners and your own choice for every account you can see."""
    may = manages(principal.role)
    return AccountSharingList(
        accounts=[AccountSharingOut.of(a, manages=may) for a in await store.sharing()],
        new_accounts=await store.new_account_level(),  # type: ignore[arg-type]
    )


@router.put(
    "/accounts/{account_id}/sharing",
    operation_id="setAccountSharing",
    response_model=AccountSharingOut,
    responses=ERRORS,
)
async def set_account_sharing(
    account_id: UUID, body: SharingIn, write: Writer, principal: Caller
) -> JSONResponse:
    """Your own choice for an account you own. Every phone of the household loads again."""

    async def work(desk: Desk[SqlSearchStore]) -> AccountSharingOut:
        found = await sharing.set_level(sharing_desk(desk), account_id, body.visibility)
        return AccountSharingOut.of(found, manages=manages(principal.role))

    return await write.run(body, work, permission=Permission.HOUSEHOLD_READ)


@router.put(
    "/accounts/{account_id}/owners",
    operation_id="setAccountOwners",
    response_model=AccountSharingOut,
    responses=ERRORS,
)
async def set_account_owners(
    account_id: UUID, body: OwnersIn, write: Writer, principal: Caller
) -> JSONResponse:
    """The complete list of owners and their shares; an owner you add sees all of the account."""

    async def work(desk: Desk[SqlSearchStore]) -> AccountSharingOut:
        may = manages(principal.role)
        found = await sharing.set_owners(
            sharing_desk(desk),
            account_id,
            [(o.person_id, o.share_bps) for o in body.owners],
            manages=may,
        )
        return AccountSharingOut.of(found, manages=may)

    return await write.run(body, work, permission=Permission.HOUSEHOLD_READ)
