"""Versions on top of a transaction: category splits, tags, note (docs/specs/M1.8.md §3.6).

Every change, by a person or the engine, is a new `txn_annotation` version with its splits. The
newest is current and none is ever edited. Two things outside a person's control can leave the
current version wrong, and both are repaired here in the transaction that causes them:

- the bank changes an amount: the splits no longer add up (INV-01)
- a pending row posts, or a manual entry is corrected: the facts move to another row, and a
  person's edits must move with them
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Protocol
from uuid import UUID

PERSON = "person"
CHOSEN = "chosen"  # reason: a person decided the category
KEPT = "kept"  # reason: a person changed something else and left the category
AMOUNT_CHANGED = "carried:split_amount_changed"


@dataclass(frozen=True, slots=True)
class Split:
    category_id: UUID
    amount_minor: int
    person_id: UUID | None = None
    memo: str | None = None


@dataclass(frozen=True, slots=True)
class Version:
    version: int
    author: str
    step: str
    reason: str | None = None
    needs_review: bool = False
    tags: tuple[str, ...] = ()
    excluded: bool = False
    business: bool = False
    note: str | None = None
    property_id: UUID | None = None
    tax_relevance: str | None = None
    engine_version: str | None = None
    inputs_hash: str | None = None
    edit_id: UUID | None = None  # the logged action it belongs to; moves along when carried
    splits: tuple[Split, ...] = ()


@dataclass(frozen=True, slots=True)
class Versioned:
    """A transaction's amount and its current version, if it has one."""

    amount_minor: int
    current: Version | None


class VersionStore(Protocol):
    async def lock_ledger(self) -> None:
        """Until the transaction ends, nothing else changes this household's transactions,
        versions or links."""
        ...

    async def versioned(self, txn_id: UUID) -> Versioned | None: ...
    async def add_versions(self, versions: Sequence[tuple[UUID, Version]]) -> None: ...


def fit(version: Version, amount_minor: int) -> Version:
    """The same decision for another amount.

    One category simply takes the new amount. How a person would divide a different total among
    several is their call, so the whole amount goes to the largest part and to Review.
    """
    splits = version.splits
    if not splits or sum(s.amount_minor for s in splits) == amount_minor:
        return version
    if len(splits) == 1:
        return replace(version, splits=(replace(splits[0], amount_minor=amount_minor),))
    largest = max(splits, key=lambda s: abs(s.amount_minor))  # the first of equals
    return replace(
        version,
        reason=AMOUNT_CHANGED,
        needs_review=True,
        splits=(Split(largest.category_id, amount_minor),),
    )


async def refit(store: VersionStore, txn_id: UUID) -> bool:
    """After the bank changed a row: make the current version add up again (INV-01)."""
    row = await store.versioned(txn_id)
    if row is None or row.current is None:
        return False
    fitted = fit(row.current, row.amount_minor)
    if fitted is row.current:
        return False
    await store.add_versions([(txn_id, replace(fitted, version=fitted.version + 1))])
    return True


async def carry_edits(store: VersionStore, old_id: UUID, new_id: UUID) -> bool:
    """`new_id` replaced `old_id`: a person's edits move along. Automatic categories don't, the
    new row gets its own; and edits a person already made on the new row win."""
    old, new = await store.versioned(old_id), await store.versioned(new_id)
    if old is None or new is None or old.current is None or old.current.step != PERSON:
        return False
    if new.current is not None and new.current.step == PERSON:
        return False
    number = new.current.version + 1 if new.current else 1
    await store.add_versions(
        [(new_id, replace(fit(old.current, new.amount_minor), version=number))]
    )
    return True
