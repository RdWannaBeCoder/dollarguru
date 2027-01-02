"""The review queue: what nothing could decide for sure, grouped (FR-440; M1.8 §3.8).

One card per merchant, direction and currency, or per transaction when the wording names no
merchant; the biggest total comes first. Rows that could be one side of several transfers get a
transfer card instead, with the possible partners.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.ledger.application import edits, rulebook
from dollarguru.contexts.ledger.application.accounts import InvalidInputError
from dollarguru.contexts.ledger.application.desk import MAX_BULK, Categories, Desk
from dollarguru.contexts.ledger.application.edits import EditResult
from dollarguru.core.money import Money, sum_money

SAMPLES = 5


@dataclass(frozen=True, slots=True)
class ReviewTxn:
    txn_id: UUID
    account_id: UUID
    day: date | None
    amount: Money
    description: str
    merchant_key: str | None
    merchant_name: str | None
    step: str
    category_id: UUID


@dataclass(frozen=True, slots=True)
class Candidate:
    link_id: UUID
    other: ReviewTxn


@dataclass(frozen=True, slots=True)
class Card:
    kind: str  # suggestion | uncategorized | check | transfer
    title: str
    merchant_key: str | None
    direction: str
    count: int
    total: Money
    category_id: UUID | None  # what is suggested or set now; None: nothing yet
    txn_ids: tuple[UUID, ...]  # what a decision applies to: exactly what the person saw
    samples: tuple[ReviewTxn, ...]
    candidates: tuple[Candidate, ...] = ()


@dataclass(frozen=True, slots=True)
class Queue:
    cards: tuple[Card, ...]
    transactions: int


class ReviewStore(rulebook.RuleStore, Protocol):
    async def review_rows(self) -> list[ReviewTxn]:
        """Current rows that need review and wait on no transfer, newest first."""
        ...

    async def review_transfers(self) -> list[tuple[UUID, ReviewTxn, ReviewTxn]]:
        """Suggested transfers: (link, money out, money in), newest first."""
        ...


def _group(rows: Sequence[ReviewTxn], uncategorized: UUID) -> Card:
    first = rows[0]
    currency = first.amount.currency
    if first.step == "claude":
        kind = "suggestion"
    elif first.category_id == uncategorized:
        kind = "uncategorized"
    else:
        kind = "check"  # a split that no longer added up, or a rule on an unsure row
    return Card(
        kind=kind,
        title=first.merchant_name or first.description,
        merchant_key=first.merchant_key,
        direction="out" if first.amount.is_negative() else "in",
        count=len(rows),
        total=sum_money([r.amount for r in rows], currency),
        category_id=None if kind == "uncategorized" else first.category_id,
        txn_ids=tuple(r.txn_id for r in rows[:MAX_BULK]),
        samples=tuple(rows[:SAMPLES]),
    )


async def queue(store: ReviewStore) -> Queue:
    uncategorized = (await Categories.load(store)).uncategorized
    groups: dict[tuple[object, ...], list[ReviewTxn]] = {}
    rows = await store.review_rows()
    for r in rows:
        who = r.merchant_key or r.txn_id
        key = (who, r.amount.is_negative(), r.amount.currency.code, r.step, r.category_id)
        groups.setdefault(key, []).append(r)
    cards = [_group(g, uncategorized) for g in groups.values()]
    transfers: dict[UUID, tuple[ReviewTxn, list[Candidate]]] = {}
    seen: set[UUID] = set()
    for link_id, out, inn in await store.review_transfers():
        transfers.setdefault(out.txn_id, (out, []))[1].append(Candidate(link_id, inn))
        seen |= {out.txn_id, inn.txn_id}
    cards += [
        Card(
            kind="transfer",
            title=out.description,
            merchant_key=None,
            direction="out",
            count=1,
            total=out.amount,
            category_id=None,
            txn_ids=(out.txn_id,),
            samples=(out,),
            candidates=tuple(candidates),
        )
        for out, candidates in transfers.values()
    ]
    cards.sort(key=lambda c: (-abs(c.total.amount_minor), c.title, str(c.txn_ids[0])))
    return Queue(tuple(cards), len(rows) + len(seen))


async def decide[S: ReviewStore](
    desk: Desk[S], txn_ids: Sequence[UUID], category_id: UUID, *, always: bool
) -> tuple[EditResult, UUID | None]:
    """Accept or change a card. `always` also makes the rule for its merchant, active at once
    because the person asked for it; it decides what arrives from now on."""
    result = await edits.bulk_edit(desk, category_id, txn_ids=txn_ids, action="review")
    if not always:
        return result, None
    rows = await desk.store.edit_rows(sorted(set(txn_ids)))
    keys = {r.merchant_key for r in rows}
    if len(keys) != 1 or None in keys:
        raise InvalidInputError("a rule needs one merchant behind all of these transactions")
    [key] = keys
    category = (await Categories.load(desk.store)).usable(category_id)
    conditions: dict[str, object] = {"merchant": key}
    directions = {r.amount.is_negative() for r in rows}
    if len(directions) == 1:
        conditions["direction"] = "out" if directions.pop() else "in"
    # The rule names the shop, so where nobody else sees these purchases it is one's own.
    closed = await desk.store.closed()
    personal = all(r.account_id in closed for r in rows)
    owner = await desk.store.me() if personal else None
    await desk.store.drop_proposals(
        [
            r.rule_id
            for r in await desk.store.merchant_rules(str(key))
            if r.status == "proposed" and r.person_id == owner
        ]
    )
    rule = await rulebook.create(
        desk, None, conditions, {"set_category": category.ref}, past=False, personal=personal
    )
    return result, rule.rule.rule_id
