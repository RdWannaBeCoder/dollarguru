"""Finding transactions and explaining them (FR-028, FR-031; docs/specs/M1.8.md §4)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.ledger.application.accounts import InvalidInputError, NotFoundError
from dollarguru.contexts.ledger.application.desk import OUT_OF_SIGHT
from dollarguru.contexts.ledger.application.versions import AMOUNT_CHANGED, KEPT
from dollarguru.core.money import Money

VIEWS = frozenset({"all", "review", "income", "transfers"})
PAGE_MAX = 200
ESTIMATES = frozenset({"provider", "claude"})


@dataclass(frozen=True, slots=True)
class Filter:
    text: str | None = None
    first_day: date | None = None
    last_day: date | None = None
    amount_min: Decimal | None = None  # sizes in the transaction's own currency
    amount_max: Decimal | None = None
    direction: str | None = None
    account_ids: tuple[UUID, ...] = ()
    category_ids: tuple[UUID, ...] = ()  # a parent includes the categories under it
    tag: str | None = None
    merchant_key: str | None = None
    view: str = "all"

    def check(self) -> None:
        if self.view not in VIEWS:
            raise InvalidInputError(f"view is one of {', '.join(sorted(VIEWS))}")
        if self.direction not in {None, "in", "out"}:
            raise InvalidInputError("direction is in or out")
        if self.first_day and self.last_day and self.first_day > self.last_day:
            raise InvalidInputError("the first day is after the last")
        for amount in (self.amount_min, self.amount_max):
            if amount is not None and (not amount.is_finite() or amount < 0):
                raise InvalidInputError("amounts are zero or more")

    @property
    def text_amount(self) -> Decimal | None:
        """ "24.50" also finds the amount, not only words."""
        try:
            value = Decimal((self.text or "").replace("$", "").replace(",", "").strip())
        except InvalidOperation:
            return None
        return abs(value) if value.is_finite() else None


@dataclass(frozen=True, slots=True)
class Cursor:
    day: date | None  # None: still among the pending rows
    txn_id: UUID

    def __str__(self) -> str:
        return f"{self.day.isoformat() if self.day else 'pending'}~{self.txn_id}"

    @classmethod
    def parse(cls, value: str) -> Cursor:
        day, _, ident = value.partition("~")
        try:
            return cls(None if day == "pending" else date.fromisoformat(day), UUID(ident))
        except ValueError:
            raise InvalidInputError("bad cursor") from None


@dataclass(frozen=True, slots=True)
class CategoryRef:
    category_id: UUID
    key: str | None
    name: str
    group: str


@dataclass(frozen=True, slots=True)
class FoundTxn:
    txn_id: UUID
    account_id: UUID
    account_name: str
    posted_on: date | None
    authorized_at: datetime | None
    amount: Money
    description: str
    merchant_key: str | None
    merchant_name: str | None
    kind: str
    source: str
    version: int  # 0: not categorized yet
    step: str | None
    reason: str | None
    needs_review: bool
    category: CategoryRef | None  # of the largest split
    splits: int
    tags: tuple[str, ...]
    excluded: bool
    business: bool
    note: str | None
    transfer_id: UUID | None

    @property
    def estimate(self) -> bool:
        """The provider's or Claude's word, not a rule, a known merchant or a person."""
        return self.step in ESTIMATES


@dataclass(frozen=True, slots=True)
class SplitView:
    category: CategoryRef
    amount: Money
    memo: str | None


@dataclass(frozen=True, slots=True)
class LinkView:
    link_id: UUID
    status: str  # linked | suggested
    other: FoundTxn
    fx_rate: Decimal | None
    by_hand: bool


@dataclass(frozen=True, slots=True)
class Detail:
    txn: FoundTxn
    why: str
    splits: tuple[SplitView, ...]
    links: tuple[LinkView, ...]
    similar: int  # other rows of the merchant nobody decided by hand


@dataclass(frozen=True, slots=True)
class PastVersion:
    version: int
    at: datetime
    author: str
    author_name: str | None
    step: str
    reason: str | None
    needs_review: bool
    categories: tuple[CategoryRef, ...]
    tags: tuple[str, ...]
    excluded: bool
    business: bool
    note: str | None
    edit_id: UUID | None


@dataclass(frozen=True, slots=True)
class MerchantHit:
    key: str
    name: str
    count: int
    category_id: UUID | None


class SearchStore(Protocol):
    async def search(self, flt: Filter, before: Cursor | None, limit: int) -> list[FoundTxn]: ...
    async def found(self, txn_ids: Sequence[UUID]) -> list[FoundTxn]: ...
    async def split_views(self, txn_id: UUID, version: int) -> list[SplitView]: ...
    async def links_of(self, txn_id: UUID) -> list[tuple[UUID, str, UUID, Decimal | None, bool]]:
        """(link, status, other side, rate, made by hand) for linked and suggested ones."""
        ...

    async def linked_elsewhere(self, txn_ids: Sequence[UUID]) -> set[UUID]:
        """Those linked to a row this person can't see."""
        ...

    async def similar(self, merchant_key: str, *, limit: int) -> list[UUID]: ...
    async def versions_of(self, txn_id: UUID) -> list[PastVersion]: ...
    async def merchants(self, wanted: str, limit: int) -> list[MerchantHit]: ...
    async def rule_summaries(self, rule_ids: Sequence[UUID]) -> Mapping[UUID, str]: ...


async def find(
    store: SearchStore, flt: Filter, *, before: str | None, limit: int
) -> tuple[list[FoundTxn], str | None]:
    """Newest first, pending on top; returns the page and the cursor of the next one."""
    flt.check()
    limit = max(1, min(limit, PAGE_MAX))
    rows = await store.search(flt, Cursor.parse(before) if before else None, limit + 1)
    page = rows[:limit]
    more = len(rows) > limit
    return page, str(Cursor(page[-1].posted_on, page[-1].txn_id)) if more else None


_WHY = {
    "transfer": "Linked with the other side of a transfer",
    "wording": "Recognized from the bank's wording",
    "merchant": "The usual category for this merchant",
    "provider": "Plaid's category, an estimate",
    "claude": "Suggested by Claude, waiting for you to confirm",
}


def _undecided(reason: str | None) -> str:
    kind = (reason or "").partition(":")[2]
    if kind == "etransfer":
        return "An e-Transfer doesn't say what it was for"
    if kind in {"cheque", "withdrawal"}:
        return "The bank's wording doesn't say what it was for"
    return "Nothing recognized this transaction"


def _by_person(reason: str | None) -> str:
    if reason == AMOUNT_CHANGED:
        return "The bank changed the amount, so your split no longer added up"
    return "You left the category as it was" if reason == KEPT else "Chosen by you"


def _by_rule(reason: str | None, rules: Mapping[UUID, str]) -> str:
    try:
        return f"Your rule. {rules.get(UUID((reason or '').partition(':')[2]), '')}".strip()
    except ValueError:
        return "Your rule."


def explain(step: str | None, reason: str | None, rules: Mapping[UUID, str]) -> str:
    """ "Why this category?" in one sentence, for every step and reason we write."""
    match step:
        case None:
            return "Not categorized yet"
        case "person":
            why = _by_person(reason)
        case "rule":
            why = _by_rule(reason, rules)
        case "none":
            why = _undecided(reason)
        case _:
            why = _WHY.get(step, "Categorized automatically")
    return why


def _rule_ids(items: Sequence[tuple[str | None, str | None]]) -> list[UUID]:
    out: set[UUID] = set()
    for step, reason in items:
        if step == "rule" and reason:
            try:
                out.add(UUID(reason.partition(":")[2]))
            except ValueError:
                continue
    return sorted(out)


async def detail(store: SearchStore, txn_id: UUID) -> Detail:
    found = await store.found([txn_id])
    if not found:
        raise NotFoundError("no such transaction")
    [txn] = found
    links = await store.links_of(txn_id)
    others = {o.txn_id: o for o in await store.found([x[2] for x in links])}
    alike = await store.similar(txn.merchant_key, limit=10_000) if txn.merchant_key else []
    rules = await store.rule_summaries(_rule_ids([(txn.step, txn.reason)]))
    return Detail(
        txn=txn,
        why=(
            f"Linked as a transfer. {OUT_OF_SIGHT}"
            if await store.linked_elsewhere([txn_id])
            else explain(txn.step, txn.reason, rules)
        ),
        splits=tuple(await store.split_views(txn_id, txn.version)),
        links=tuple(
            LinkView(link_id, status, others[other], rate, by_hand)
            for link_id, status, other, rate, by_hand in links
            if other in others
        ),
        similar=len(set(alike) - {txn_id}),
    )


async def history(store: SearchStore, txn_id: UUID) -> list[tuple[PastVersion, str]]:
    """Every version, newest first, each with its reason in words."""
    versions = await store.versions_of(txn_id)
    if not versions and not await store.found([txn_id]):
        raise NotFoundError("no such transaction")
    rules = await store.rule_summaries(_rule_ids([(v.step, v.reason) for v in versions]))
    return [(v, explain(v.step, v.reason, rules)) for v in versions]


__all__ = ["Cursor", "Detail", "Filter", "FoundTxn", "detail", "find", "history"]
