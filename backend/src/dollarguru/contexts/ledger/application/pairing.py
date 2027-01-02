"""Transfers a person links, confirms or takes apart (FR-025; M1.8 §3.3)."""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal
from uuid import UUID

from dollarguru.contexts.ledger.application.accounts import (
    ConflictError,
    InvalidInputError,
    NotFoundError,
)
from dollarguru.contexts.ledger.application.classification import transfer_category
from dollarguru.contexts.ledger.application.desk import (
    Categories,
    Desk,
    DeskStore,
    EditRow,
    Transfer,
    log,
)
from dollarguru.contexts.ledger.application.edits import changed
from dollarguru.contexts.ledger.application.versions import Split, Version
from dollarguru.engines.categorize import TRANSFER, Step, kind_for

_RATE_SCALE = Decimal("0.0000000001")  # transfer_link.fx_rate is NUMERIC(18,10)


async def _sides[S: DeskStore](
    desk: Desk[S], out_id: UUID, in_id: UUID
) -> tuple[EditRow, EditRow, Decimal | None]:
    rows = {r.txn_id: r for r in await desk.store.edit_rows([out_id, in_id])}
    if out_id not in rows or in_id not in rows:
        raise NotFoundError("no such transaction")
    out, inn = rows[out_id], rows[in_id]
    out.check_link()
    inn.check_link()
    if out.day is None or inn.day is None:
        raise InvalidInputError("a transaction without a date cannot be linked yet")
    if out.account_id == inn.account_id:
        raise InvalidInputError("a transfer joins two different accounts")
    if not out.amount.is_negative() or not inn.amount.is_positive():
        raise InvalidInputError("a transfer needs money out on one side and money in on the other")
    if out.amount.currency == inn.amount.currency:
        if out.amount != -inn.amount:
            raise InvalidInputError("in one currency, both sides must be the same amount")
        return out, inn, None
    # INV-02: two currencies link by hand only, and the rate they imply is kept.
    rate = (inn.amount.to_decimal() / -out.amount.to_decimal()).quantize(
        _RATE_SCALE, rounding=ROUND_HALF_EVEN
    )
    if rate <= 0:
        raise InvalidInputError("these amounts imply no usable exchange rate")
    return out, inn, rate


async def _linked[S: DeskStore](
    desk: Desk[S], transfer: Transfer, out: EditRow, inn: EditRow, action: str
) -> UUID:
    """Log a link that now exists and give both sides the category it means."""
    categories = await Categories.load(desk.store)
    accounts = await desk.store.account_facts()
    edit_id = desk.ids.new()
    # The plan the wording (or a person) already gave the outgoing side, if it is not split.
    splits = out.current.splits if out.current else ()
    worded = categories.rows[splits[0].category_id].ref if len(splits) == 1 else None
    meaning = {
        out.txn_id: transfer_category(
            (out.account_id, accounts[out.account_id]),
            (inn.account_id, accounts[inn.account_id]),
            worded,
            await desk.store.closed(),
        ),
        inn.txn_id: TRANSFER,
    }
    # Undoing ends the link and remembers nothing: a pair the engine had suggested comes back as
    # a suggestion by itself.
    link = {"id": str(transfer.link_id), "before": "broken", "after": "linked"}
    detail: dict[str, object] = {"txns": 2, "links": [link]}
    await log(desk, edit_id, action, detail, target=("transfer_link", transfer.link_id))
    versions: list[tuple[UUID, Version]] = []
    for row in (out, inn):
        old = row.current
        versions.append(
            (
                row.txn_id,
                Version(
                    version=old.version + 1 if old else 1,
                    author=desk.actor,
                    step=Step.TRANSFER.value,
                    reason="transfer:linked",
                    tags=old.tags if old else (),
                    excluded=old.excluded if old else False,
                    business=old.business if old else False,
                    note=old.note if old else None,
                    edit_id=edit_id,
                    splits=(
                        Split(
                            categories.by_ref[meaning[row.txn_id]].category_id,
                            row.amount.amount_minor,
                        ),
                    ),
                ),
            )
        )
    await desk.store.add_versions(versions)
    kinds = [
        (r.txn_id, kind_for(c, categories.by_ref[c].group, r.amount))
        for r in (out, inn)
        for c in [meaning[r.txn_id]]
    ]
    await desk.store.set_kinds(kinds)
    await desk.store.forget_suggestions([out.txn_id, inn.txn_id])
    await changed(desk, {out.txn_id, inn.txn_id})  # frees rows that were other candidates
    return edit_id


async def link[S: DeskStore](desk: Desk[S], out_id: UUID, in_id: UUID) -> tuple[Transfer, UUID]:
    """Link two rows by hand, whatever the engine thought of them."""
    await desk.store.lock_ledger()
    out, inn, rate = await _sides(desk, out_id, in_id)
    if out.link_id is not None or inn.link_id is not None:
        raise ConflictError("one of these is already part of a transfer; unlink it first")
    transfer = Transfer(desk.ids.new(), out_id, in_id, "linked", "user", rate)
    await desk.store.forget_suggestions([out_id, in_id])
    await desk.store.add_transfer(transfer, desk.actor, desk.now)
    return transfer, await _linked(desk, transfer, out, inn, "link_transfer")


async def confirm[S: DeskStore](desk: Desk[S], link_id: UUID) -> tuple[Transfer, UUID]:
    """Accept a suggested transfer; other suggestions for either side go away."""
    await desk.store.lock_ledger()
    found = await desk.store.transfer(link_id)
    if found is None:
        raise NotFoundError("no such transfer")
    if found.status != "suggested":
        raise ConflictError("this transfer was already decided")
    out, inn, _ = await _sides(desk, found.out_id, found.in_id)
    if out.link_id is not None or inn.link_id is not None:
        raise ConflictError("one of these is already part of a transfer; unlink it first")
    await desk.store.set_transfer(link_id, "linked", desk.actor, desk.now)
    return found, await _linked(desk, found, out, inn, "confirm_transfer")


async def unlink[S: DeskStore](desk: Desk[S], link_id: UUID) -> UUID:
    """Not a transfer: remembered, so the engine never links or suggests this pair again."""
    await desk.store.lock_ledger()
    found = await desk.store.transfer(link_id)
    if found is None:
        raise NotFoundError("no such transfer")
    if found.status not in {"linked", "suggested"}:
        raise ConflictError("this transfer was already taken apart")
    await desk.store.set_transfer(link_id, "rejected", desk.actor, desk.now)
    edit_id = desk.ids.new()
    links = [{"id": str(link_id), "before": found.status, "after": "rejected"}]
    await log(desk, edit_id, "unlink_transfer", {"links": links}, target=("transfer_link", link_id))
    await changed(desk, {found.out_id, found.in_id})
    return edit_id
