"""A person's changes to transactions, and undoing them (FR-022, FR-031; M1.8 §3.6).

Nothing is overwritten: a change is a new version on top of the bank's row. Choosing a category
makes the row the person's own, and no later classification touches it. A linked transfer keeps
its category while someone only adds a note or a tag; giving it an ordinary category means it is
no transfer after all, so the link is rejected and never made again.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from uuid import UUID

from dollarguru.contexts.ledger.application import rulebook
from dollarguru.contexts.ledger.application.accounts import (
    ConflictError,
    InvalidInputError,
    NotFoundError,
)
from dollarguru.contexts.ledger.application.classification import CategoryRow
from dollarguru.contexts.ledger.application.desk import (
    MAX_BULK,
    Categories,
    Desk,
    DeskStore,
    EditRow,
    LoggedEdit,
    log,
)
from dollarguru.contexts.ledger.application.events import TRANSACTIONS_CHANGED, changed_rows
from dollarguru.contexts.ledger.application.versions import (
    CHOSEN,
    KEPT,
    PERSON,
    Split,
    Version,
    fit,
)
from dollarguru.engines.categorize import PAIRABLE, Step, fits, kind_for

MAX_SPLITS = 20
MAX_NOTE = 2000
MAX_TAGS = 20
MAX_TAG = 40
UNDO = "undo"


class VersionConflictError(ConflictError):
    """Someone, or the classifier, changed the row since the caller read it."""

    code = "version_conflict"


@dataclass(frozen=True, slots=True)
class Change:
    """None leaves a field as it is."""

    category_id: UUID | None = None
    splits: tuple[Split, ...] | None = None  # instead of `category_id`; must add up
    tags: tuple[str, ...] | None = None
    note: str | None = None  # "" removes it
    excluded: bool | None = None
    business: bool | None = None

    @property
    def decides(self) -> bool:
        return self.category_id is not None or self.splits is not None


@dataclass(frozen=True, slots=True)
class EditResult:
    edit_id: UUID | None  # None: nothing differed, nothing was written
    changed: int
    skipped: int = 0


def clean_tags(tags: Sequence[str]) -> tuple[str, ...]:
    cleaned = {" ".join(t.split()) for t in tags}
    if len(cleaned) > MAX_TAGS or not all(1 <= len(t) <= MAX_TAG for t in cleaned):
        raise InvalidInputError(f"at most {MAX_TAGS} tags of 1 to {MAX_TAG} characters")
    return tuple(sorted(cleaned))


def _splits(row: EditRow, change: Change, categories: Categories) -> tuple[Split, ...]:
    amount = row.amount.amount_minor
    if change.splits is not None:
        if change.category_id is not None:
            raise InvalidInputError("send a category or splits, not both")
        if not 1 <= len(change.splits) <= MAX_SPLITS:
            raise InvalidInputError(f"a transaction has 1 to {MAX_SPLITS} splits")
        if any(s.amount_minor == 0 for s in change.splits):
            raise InvalidInputError("a split cannot be zero")
        if sum(s.amount_minor for s in change.splits) != amount:
            raise InvalidInputError(f"the splits must add up to {row.amount.to_decimal()}")
        for s in change.splits:
            categories.usable(s.category_id)
        return change.splits
    if change.category_id is not None:
        categories.usable(change.category_id)
        return (Split(change.category_id, amount),)
    if row.current is not None and row.current.splits:
        return row.current.splits
    return (Split(categories.uncategorized, amount),)


def next_version(
    row: EditRow, change: Change, categories: Categories, *, actor: str, edit_id: UUID
) -> Version | None:
    """The version a change leads to; None when it would say nothing new."""
    old = row.current or Version(0, actor, Step.NONE.value, needs_review=True)
    if change.note is not None and len(change.note) > MAX_NOTE:
        raise InvalidInputError(f"a note has at most {MAX_NOTE} characters")
    new = replace(
        old,
        splits=_splits(row, change, categories),
        tags=clean_tags(change.tags) if change.tags is not None else old.tags,
        note=(change.note.strip() or None) if change.note is not None else old.note,
        excluded=old.excluded if change.excluded is None else change.excluded,
        business=old.business if change.business is None else change.business,
    )
    if change.decides:
        new = replace(new, step=PERSON, reason=CHOSEN, needs_review=False)
    elif new == old:
        return None
    elif old.step not in {PERSON, Step.TRANSFER.value}:
        new = replace(new, step=PERSON, reason=KEPT)
    if new == old:
        return None
    if new.step == PERSON:
        new = replace(new, engine_version=None, inputs_hash=None)
    return replace(new, version=old.version + 1, author=actor, edit_id=edit_id)


def _main(version: Version) -> UUID:
    return max(version.splits, key=lambda s: abs(s.amount_minor)).category_id


def _stays_transfer(category: CategoryRow) -> bool:
    """Naming a transfer more precisely (your own savings category) keeps its link."""
    if category.key is None:
        return category.group in {"savings", "debt"}
    return category.key in PAIRABLE


def _check_links(versions: Sequence[tuple[EditRow, Version]], categories: Categories) -> None:
    for row, version in versions:
        if not _stays_transfer(categories.rows[_main(version)]):
            row.check_link()


async def write[S: DeskStore](
    desk: Desk[S],
    rows: Sequence[EditRow],
    change: Change,
    action: str,
    *,
    target: tuple[str, UUID] | None = None,
) -> EditResult:
    """Apply one change to `rows` as one logged action. The caller holds the ledger lock."""
    categories = await Categories.load(desk.store)
    edit_id = desk.ids.new()
    versions = [
        (row, v)
        for row in rows
        if (v := next_version(row, change, categories, actor=desk.actor, edit_id=edit_id))
    ]
    if not versions:
        return EditResult(None, 0, len(rows))
    links: list[dict[str, str]] = []
    kinds: list[tuple[UUID, str]] = []
    freed: set[UUID] = set()
    if change.decides:
        _check_links(versions, categories)
    for row, version in versions:
        main = categories.rows[_main(version)]
        if change.decides:
            kinds.append((row.txn_id, kind_for(main.ref, main.group, row.amount)))
        if change.decides and row.suggested:
            freed.add(row.txn_id)
        if change.decides and row.link_id is not None and not _stays_transfer(main):
            transfer = await desk.store.transfer(row.link_id)
            if transfer is None or transfer.status != "linked":
                continue  # both sides are in this edit; the first one ended the link
            await desk.store.set_transfer(row.link_id, "rejected", desk.actor, desk.now)
            links.append({"id": str(row.link_id), "before": "linked", "after": "rejected"})
            freed |= {transfer.out_id, transfer.in_id}
    detail: dict[str, object] = {"txns": len(versions)}
    if change.category_id is not None:
        detail["category_id"] = str(change.category_id)
    if links:
        detail["links"] = links
    first = versions[0][0].txn_id
    await log(desk, edit_id, action, detail, target=target or ("txn", first))
    await desk.store.add_versions([(row.txn_id, v) for row, v in versions])
    await desk.store.set_kinds(kinds)
    if freed:
        await changed(desk, freed)
    if change.category_id is not None:
        closed = await desk.store.closed()
        seen = {(r.merchant_key, r.account_id in closed) for r, _ in versions if r.merchant_key}
        for key, personal in sorted(seen):
            await rulebook.learn(desk, key, personal=personal)
    return EditResult(edit_id, len(versions), len(rows) - len(versions))


async def changed[S: DeskStore](desk: Desk[S], txn_ids: set[UUID]) -> None:
    """Have the classifier look at these rows again (their links or versions went away)."""
    payload = await changed_rows(desk.store, sorted(txn_ids))
    await desk.emit(TRANSACTIONS_CHANGED, min(txn_ids), payload)


async def edit_transaction[S: DeskStore](
    desk: Desk[S], txn_id: UUID, change: Change, *, expected_version: int
) -> EditResult:
    await desk.store.lock_ledger()
    rows = await desk.store.edit_rows([txn_id])
    if not rows:
        raise NotFoundError("no such transaction")
    version = rows[0].current.version if rows[0].current else 0
    if version != expected_version:
        raise VersionConflictError("this transaction changed since you opened it")
    if change == Change():
        raise InvalidInputError("nothing to change")
    return await write(desk, rows, change, "categorize" if change.decides else "annotate")


async def bulk_edit[S: DeskStore](
    desk: Desk[S],
    category_id: UUID,
    *,
    txn_ids: Sequence[UUID] = (),
    merchant_key: str | None = None,
    action: str = "bulk_categorize",
) -> EditResult:
    """One category for the rows named, or for a merchant's rows nobody decided by hand.

    By merchant, rows the category cannot describe (a refund called income) are left alone.
    """
    if bool(txn_ids) == (merchant_key is not None):
        raise InvalidInputError("send transaction ids or a merchant")
    if len(set(txn_ids)) > MAX_BULK:
        raise InvalidInputError(f"at most {MAX_BULK} transactions at once")
    await desk.store.lock_ledger()
    categories = await Categories.load(desk.store)
    category = categories.usable(category_id)
    if merchant_key is not None:
        ids = await desk.store.similar(merchant_key, limit=MAX_BULK * 20)
        groups = {c.ref: c.group for c in categories.rows.values()}
        found = [
            r
            for r in await desk.store.edit_rows(ids)
            if fits(category.ref, r.amount, groups)
            and not r.linked_elsewhere
            and not (r.current and {s.category_id for s in r.current.splits} == {category_id}
                     and not r.current.needs_review)
        ]  # fmt: skip
    else:
        found = await desk.store.edit_rows(sorted(set(txn_ids)))
        if len(found) != len(set(txn_ids)):
            raise ConflictError("some of these transactions were replaced or removed; reload")
    return await write(desk, found, Change(category_id=category_id), action)


# ------------------------------------------------------------------------------------ undo


def undoable(edit: LoggedEdit) -> bool:
    return (
        edit.undoes is None
        and not edit.undone
        and not edit.out_of_sight
        and bool(edit.detail.get("txns") or edit.detail.get("links"))
    )


async def _restore_links[S: DeskStore](
    desk: Desk[S], edit: LoggedEdit
) -> tuple[list[dict[str, str]], set[UUID]]:
    """Put links back as they were, unless they changed again since or no longer can be."""
    links = edit.detail.get("links")
    done: list[dict[str, str]] = []
    touched: set[UUID] = set()
    for item in links if isinstance(links, list) else ():
        transfer = await desk.store.transfer(UUID(item["id"]))
        if transfer is None or transfer.status != item["after"]:
            continue
        sides = [transfer.out_id, transfer.in_id]
        if item["before"] in {"linked", "suggested"}:
            rows = await desk.store.edit_rows(sides)
            if len(rows) != len(sides) or any(r.link_id not in {None, transfer.link_id}
                                              for r in rows):  # fmt: skip
                continue
        await desk.store.set_transfer(transfer.link_id, item["before"], desk.actor, desk.now)
        done.append({"id": item["id"], "before": item["after"], "after": item["before"]})
        touched |= set(sides)
    return done, touched


async def undo[S: DeskStore](desk: Desk[S], edit_id: UUID) -> EditResult:
    """Write versions that restore what each row had before the edit. Rows changed again since
    keep their newer state and are counted as skipped."""
    await desk.store.lock_ledger()
    edit = await desk.store.edit(edit_id)
    if edit is None:
        raise NotFoundError("no such edit")
    if edit.undone:
        raise ConflictError("this was already undone")
    if edit.out_of_sight:
        raise ConflictError("this also changed something you can't see, so you can't undo it")
    if not undoable(edit):
        raise ConflictError("this action cannot be undone here")
    categories = await Categories.load(desk.store)
    before = dict(await desk.store.before_edit(edit_id))
    rows = await desk.store.edit_rows(sorted(before))
    undo_id = desk.ids.new()
    versions: list[tuple[UUID, Version]] = []
    kinds: list[tuple[UUID, str]] = []
    for row in rows:
        if row.current is None:  # it has the edit's version; never reached
            continue
        old = before[row.txn_id] or Version(
            0,
            desk.actor,
            Step.NONE.value,
            reason="undone",
            needs_review=True,
            splits=(Split(categories.uncategorized, row.amount.amount_minor),),
        )
        restored = replace(
            fit(old, row.amount.amount_minor),
            version=row.current.version + 1,
            author=desk.actor,
            edit_id=undo_id,
        )
        versions.append((row.txn_id, restored))
        if restored.splits:
            main = categories.rows[_main(restored)]
            kinds.append((row.txn_id, kind_for(main.ref, main.group, row.amount)))
    links, touched = await _restore_links(desk, edit)
    skipped = await desk.store.edited_rows(edit_id) - len(versions)
    detail: dict[str, object] = {"txns": len(versions), "skipped": skipped}
    if links:
        detail["links"] = links
    await log(desk, undo_id, UNDO, detail, target=("ledger_edit", edit_id), undoes=edit_id)
    await desk.store.add_versions(versions)
    await desk.store.set_kinds(kinds)
    touched |= {t for t, _ in versions}
    if touched:
        await changed(desk, touched)
    return EditResult(undo_id, len(versions), skipped)
