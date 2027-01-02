"""What the person-facing ledger services share: one household transaction at a time.

`Desk` bundles the store, who is acting and when, the audit chain and the outbox. Every write
goes through `log`, so one action is one `ledger_edit` row and one audit entry, whether it
touched one transaction or fifty (docs/specs/M1.8.md §3.6).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.ledger.application.accounts import (
    ConflictError,
    InvalidInputError,
    NotFoundError,
)
from dollarguru.contexts.ledger.application.classification import CategoryRow, Closed
from dollarguru.contexts.ledger.application.events import Places
from dollarguru.contexts.ledger.application.versions import Version, VersionStore
from dollarguru.contexts.platform.application.audit import AuditEntry, AuditStore, record
from dollarguru.core.money import Money
from dollarguru.engines.categorize import UNCATEGORIZED
from dollarguru.engines.transfers import AccountFacts

MAX_BULK = 500
OUT_OF_SIGHT = "The other side is in an account you can't see"


@dataclass(frozen=True, slots=True)
class EditRow:
    """A current transaction with everything an edit has to respect."""

    txn_id: UUID
    account_id: UUID
    day: date | None
    amount: Money
    kind: str
    merchant_key: str | None
    current: Version | None
    link_id: UUID | None  # its linked transfer, if any
    suggested: bool  # one side of a transfer that waits for an answer
    linked_elsewhere: bool = False  # its linked transfer's other side is out of sight

    def check_link(self) -> None:
        """Only someone who sees both sides of a transfer can change it (M1.12 §3.3)."""
        if self.linked_elsewhere:
            raise ConflictError(f"{OUT_OF_SIGHT}; only someone who sees both can change this")


@dataclass(frozen=True, slots=True)
class Transfer:
    link_id: UUID
    out_id: UUID
    in_id: UUID
    status: str  # linked | suggested | rejected | broken
    method: str  # heuristic | user
    fx_rate: Decimal | None


@dataclass(frozen=True, slots=True)
class LoggedEdit:
    edit_id: UUID
    actor: str
    actor_name: str | None
    action: str
    detail: Mapping[str, object]
    undoes: UUID | None
    undone: bool
    created_at: datetime
    out_of_sight: bool = False  # it also changed something this person can't see (now)


class DeskStore(VersionStore, Places, Protocol):
    async def categories(self) -> list[CategoryRow]: ...
    async def account_facts(self) -> Mapping[UUID, AccountFacts]: ...
    async def me(self) -> UUID | None:
        """The signed-in person."""
        ...

    async def closed(self) -> Closed: ...
    async def edit_rows(self, txn_ids: Sequence[UUID]) -> list[EditRow]:
        """The current rows among `txn_ids`, by id."""
        ...

    async def similar(self, merchant_key: str, *, limit: int) -> list[UUID]:
        """Rows of the merchant nobody decided by hand and no transfer links, newest first."""
        ...

    async def set_kinds(self, kinds: Sequence[tuple[UUID, str]]) -> None: ...
    async def add_edit(
        self,
        edit_id: UUID,
        actor: str,
        action: str,
        detail: Mapping[str, object],
        undoes: UUID | None,
        at: datetime,
    ) -> None: ...
    async def edit(self, edit_id: UUID) -> LoggedEdit | None: ...
    async def edits(self, before: tuple[datetime, UUID] | None, limit: int) -> list[LoggedEdit]: ...
    async def before_edit(self, edit_id: UUID) -> list[tuple[UUID, Version | None]]:
        """Rows whose current version belongs to the edit, with what they had before it."""
        ...

    async def edited_rows(self, edit_id: UUID) -> int:
        """How many rows the edit touched, replaced ones included."""
        ...

    async def transfer(self, link_id: UUID) -> Transfer | None: ...
    async def add_transfer(self, link: Transfer, actor: str, at: datetime) -> None: ...
    async def set_transfer(self, link_id: UUID, status: str, actor: str, at: datetime) -> None: ...
    async def forget_suggestions(self, txn_ids: Sequence[UUID]) -> None: ...
    async def corrections(
        self, merchant_key: str, person_id: UUID | None
    ) -> list[tuple[UUID, int]]:
        """(category, separate actions) over the merchant's rows a person decided: those in
        accounts everyone sees, or in the closed accounts of `person_id`."""
        ...

    async def merchant_name(self, merchant_key: str) -> str | None: ...


class Ids(Protocol):
    def new(self) -> UUID: ...


type Emit = Callable[[str, UUID, Mapping[str, object]], Awaitable[None]]


@dataclass(slots=True)
class Desk[S: DeskStore]:
    store: S
    audit: AuditStore
    emit: Emit
    # Queue a classification of every day: rules changed.
    reclassify: Callable[[], Awaitable[object]]
    ids: Ids
    actor: str  # user:<id>
    now: datetime


@dataclass(frozen=True, slots=True)
class Categories:
    """The household's usable categories by id."""

    rows: Mapping[UUID, CategoryRow]
    by_ref: Mapping[str, CategoryRow] = field(repr=False)

    @classmethod
    async def load(cls, store: DeskStore) -> Categories:
        rows = await store.categories()
        return cls({c.category_id: c for c in rows}, {c.ref: c for c in rows})

    @property
    def uncategorized(self) -> UUID:
        return self.by_ref[UNCATEGORIZED].category_id

    def usable(self, category_id: UUID) -> CategoryRow:
        found = self.rows.get(category_id)
        if found is None:
            raise NotFoundError("no such category")
        if found.archived:
            raise InvalidInputError("this category is hidden; show it again to use it")
        return found


async def log[S: DeskStore](
    desk: Desk[S],
    edit_id: UUID,
    action: str,
    detail: Mapping[str, object],
    *,
    target: tuple[str, UUID],
    undoes: UUID | None = None,
) -> None:
    """The household's activity log and its audit chain; ids, codes and counts only."""
    await desk.store.add_edit(edit_id, desk.actor, action, detail, undoes, desk.now)
    meta = {k: str(v) for k, v in detail.items() if not isinstance(v, list | dict)}
    await record(
        desk.audit,
        AuditEntry(
            desk.actor, f"ledger.{action}", target[0], str(target[1]),
            meta={**meta, "edit_id": str(edit_id)},
        ),
    )  # fmt: skip
