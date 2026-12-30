"""A household's own categories: two levels, hidden but never deleted (FR-021)."""

from __future__ import annotations

from dataclasses import replace
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.ledger.application.accounts import (
    ConflictError,
    InvalidInputError,
    NotFoundError,
)
from dollarguru.contexts.ledger.application.classification import CategoryRow
from dollarguru.contexts.ledger.application.desk import Categories, Desk, DeskStore, log

GROUPS = frozenset({"income", "essential", "discretionary", "savings", "debt", "business"})
MAX_NAME = 60
MAX_OWN = 200


class TaxonomyStore(DeskStore, Protocol):
    async def add_category(self, category: CategoryRow) -> None: ...
    async def update_category(self, category: CategoryRow) -> None: ...


def _name(
    name: str, parent_id: UUID | None, categories: Categories, own: UUID | None = None
) -> str:
    cleaned = " ".join(name.split())
    if not 1 <= len(cleaned) <= MAX_NAME:
        raise InvalidInputError(f"a category's name has 1 to {MAX_NAME} characters")
    if any(
        c.name.casefold() == cleaned.casefold()
        and c.parent_id == parent_id
        and not c.archived
        and c.category_id != own
        for c in categories.rows.values()
    ):
        raise ConflictError("there is already a category with this name")
    return cleaned


async def create[S: TaxonomyStore](
    desk: Desk[S], name: str, *, parent_id: UUID | None, group: str | None
) -> CategoryRow:
    """Under a top-level category it takes that one's group; on its own it needs a group."""
    await desk.store.lock_ledger()
    categories = await Categories.load(desk.store)
    if sum(c.key is None for c in categories.rows.values()) >= MAX_OWN:
        raise InvalidInputError(f"a household has at most {MAX_OWN} categories of its own")
    if parent_id is not None:
        parent = categories.usable(parent_id)
        if parent.parent_id is not None:
            raise InvalidInputError("categories have two levels; choose a top-level parent")
        if group not in {None, parent.group}:
            raise InvalidInputError("a category belongs to its parent's group")
        group = parent.group
    if group not in GROUPS:
        raise InvalidInputError(f"group is one of {', '.join(sorted(GROUPS))}")
    row = CategoryRow(
        desk.ids.new(), None, group, _name(name, parent_id, categories), parent_id=parent_id
    )
    await desk.store.add_category(row)
    detail = {"category_id": str(row.category_id)}
    await log(desk, desk.ids.new(), "create_category", detail, target=("category", row.category_id))
    return row


async def update[S: TaxonomyStore](
    desk: Desk[S], category_id: UUID, *, name: str | None, hidden: bool | None
) -> CategoryRow:
    """Rename or hide. Transactions keep a hidden category; it just can't be chosen again."""
    await desk.store.lock_ledger()
    categories = await Categories.load(desk.store)
    old = categories.rows.get(category_id)
    if old is None:
        raise NotFoundError("no such category")
    if old.key is not None:
        raise ConflictError("only your own categories can be changed")
    if name is None and hidden is None:
        raise InvalidInputError("nothing to change")
    if hidden and any(
        c.parent_id == category_id and not c.archived for c in categories.rows.values()
    ):
        raise ConflictError("hide the categories under it first")
    archived = old.archived if hidden is None else hidden
    new = replace(old, archived=archived)
    if name is not None or (old.archived and not archived):
        new = replace(new, name=_name(name or old.name, old.parent_id, categories, category_id))
    await desk.store.update_category(new)
    detail = {"category_id": str(category_id), "hidden": archived}
    await log(desk, desk.ids.new(), "change_category", detail, target=("category", category_id))
    return new
