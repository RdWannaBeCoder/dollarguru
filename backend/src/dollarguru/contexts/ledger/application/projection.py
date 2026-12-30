"""Apply projected facts to the ledger (docs/specs/M1.1.md §3.5; ADR-005).

Connectivity turns raw records into `TxnInput` / `BalanceInput` (already bound to a ledger
account, with stable ids) and calls `apply`. The ledger owns what happens next: insert or update
the transaction, supersede the pending row it replaces, hold suspected duplicates for review,
and append balance observations. Running `apply` twice on the same input changes nothing
(INV-04), and re-projection keeps every transaction id, so annotations survive.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.ledger.application.events import Places
from dollarguru.contexts.ledger.application.versions import VersionStore, carry_edits, refit
from dollarguru.core.money import Money
from dollarguru.core.provenance import Certainty, DataSource
from dollarguru.engines import dedupe
from dollarguru.engines.dedupe import Candidate

# txn.void_reason for a row the provider withdrew (Plaid `removed`, docs/specs/M1.3.md §3.4).
PROVIDER_REMOVED = "provider_removed"

TXN_KINDS = frozenset(
    {
        "spend",
        "income",
        "transfer",
        "fee",
        "interest",
        "dividend",
        "refund",
        "investment_contribution",
        "debt_principal",
        "debt_interest",
        "tax_payment",
        "adjustment",
    }
)


@dataclass(frozen=True, slots=True)
class TxnInput:
    txn_id: UUID  # stable: the same raw identity always projects onto the same row
    account_id: UUID
    connection_id: UUID | None  # None for manual entries
    raw_record_id: UUID | None  # None for manual entries (no raw record behind them)
    external_id: str
    identity: str  # "<connection>|<external id>"
    source: DataSource
    certainty: Certainty
    amount: Money
    description: str
    posted_on: date | None
    authorized_at: datetime | None
    observed_at: datetime
    pending_ref: str | None = None
    original_amount: Money | None = None
    fx_rate: Decimal | None = None
    kind: str | None = None
    # What the provider says about the row (`txn_enrichment`, M1.8 §3.2).
    bank_description: str | None = None
    provider_merchant: str | None = None
    provider_category: str | None = None
    provider_confidence: str | None = None

    @property
    def enriched(self) -> bool:
        return any(
            (
                self.bank_description,
                self.provider_merchant,
                self.provider_category,
                self.provider_confidence,
            )
        )

    @property
    def resolved_kind(self) -> str:
        if self.kind in TXN_KINDS:
            return self.kind
        if self.amount.amount_minor < 0:
            return "spend"
        return "income" if self.amount.amount_minor > 0 else "adjustment"


@dataclass(frozen=True, slots=True)
class BalanceInput:
    account_id: UUID
    as_of: datetime
    current: Money
    available: Money | None
    limit: Money | None
    source: DataSource
    source_ref: str
    certainty: Certainty = Certainty.REPORTED


@dataclass(slots=True)
class ApplyReport:
    txns_new: int = 0
    txns_updated: int = 0
    txns_unchanged: int = 0
    superseded: int = 0
    suspected_duplicates: int = 0
    balances_new: int = 0
    txns_removed: int = 0
    txns_enriched: int = 0
    accounts: set[UUID] = field(default_factory=set[UUID])
    first_day: date | None = None
    last_day: date | None = None

    def counts(self) -> dict[str, int]:
        return {
            "txns_new": self.txns_new,
            "txns_updated": self.txns_updated,
            "txns_unchanged": self.txns_unchanged,
            "superseded": self.superseded,
            "suspected_duplicates": self.suspected_duplicates,
            "balances_new": self.balances_new,
            "txns_removed": self.txns_removed,
            "txns_enriched": self.txns_enriched,
        }

    def touch(self, account_id: UUID, day: date | None) -> None:
        self.accounts.add(account_id)
        if day is not None:
            self.first_day = day if self.first_day is None else min(self.first_day, day)
            self.last_day = day if self.last_day is None else max(self.last_day, day)


class ProjectionStore(VersionStore, Places, Protocol):
    async def upsert_txn(self, txn: TxnInput, dedupe_key: str) -> str:
        """Insert or update; returns "new", "updated" or "unchanged"."""
        ...

    async def save_enrichment(self, txn: TxnInput) -> bool:
        """Keep what the provider says about the row; False when nothing changed."""
        ...

    async def candidates(self, account_id: UUID, start: date, end: date) -> list[Candidate]:
        """Current (not superseded) rows of the account whose day falls in [start, end]."""
        ...

    async def supersede(self, pending_id: UUID, posted_id: UUID) -> bool: ...
    async def decided_pairs(self, txn_id: UUID) -> frozenset[tuple[UUID, UUID]]: ...
    async def hold_duplicate(
        self, txn_id: UUID, duplicate_of: UUID, score: Decimal, review_id: UUID
    ) -> bool: ...
    async def add_balance(self, balance: BalanceInput) -> bool: ...
    async def void_txn(self, txn_id: UUID, reason: str, at: datetime) -> bool:
        """Void a current row (no-op if it is already void or doesn't exist)."""
        ...


class Ids(Protocol):
    def new(self) -> UUID: ...


WINDOW = timedelta(days=max(dedupe.PENDING_MAX_DAYS, dedupe.DUPLICATE_MAX_DAYS))


def _candidate(t: TxnInput) -> Candidate:
    return Candidate(
        txn_id=t.txn_id,
        account_id=t.account_id,
        amount=t.amount,
        description=t.description,
        posted_on=t.posted_on,
        authorized_on=t.authorized_at.date() if t.authorized_at else None,
        identity=t.identity,
        pending_ref=t.pending_ref,
        external_id=t.external_id,
    )


async def review_new(store: ProjectionStore, ids: Ids, t: TxnInput, report: ApplyReport) -> None:
    """After a new or changed row: supersede the pending row it posts, hold suspected
    duplicates for review (FR-007)."""
    me = _candidate(t)
    day = me.day
    if day is None:
        return
    pool = [
        c
        for c in await store.candidates(t.account_id, day - WINDOW, day + WINDOW)
        if c.txn_id != t.txn_id
    ]
    if not me.pending:
        pending = dedupe.match_pending(me, pool)
        if pending is not None and await store.supersede(pending, t.txn_id):
            report.superseded += 1
            await carry_edits(store, pending, t.txn_id)
        pool = [c for c in pool if c.txn_id != pending]
    decided = await store.decided_pairs(t.txn_id)
    for d in dedupe.suspected_duplicates(me, pool, decided):
        if await store.hold_duplicate(d.txn_id, d.duplicate_of, d.score, ids.new()):
            report.suspected_duplicates += 1


async def apply(
    store: ProjectionStore,
    ids: Ids,
    txns: Sequence[TxnInput],
    balances: Sequence[BalanceInput],
    report: ApplyReport | None = None,
    *,
    removals: Sequence[tuple[UUID, UUID, datetime]] = (),
) -> ApplyReport:
    """`removals`: (txn id, account id, observed at) of rows the provider withdrew. They are
    voided, never deleted, after the batch's own upserts (Plaid sends a pending row's removal
    in the same page as the posted row that replaces it)."""
    report = report or ApplyReport()
    if txns or removals:
        await store.lock_ledger()
    for t in sorted(txns, key=lambda x: (x.posted_on is not None, str(x.txn_id))):
        key = dedupe.dedupe_key(t.account_id, t.posted_on, t.amount, t.description)
        outcome = await store.upsert_txn(t, key)
        setattr(report, f"txns_{outcome}", getattr(report, f"txns_{outcome}") + 1)
        enriched = t.enriched and await store.save_enrichment(t)
        report.txns_enriched += enriched
        changed = outcome != "unchanged"
        report.touch(t.account_id, _candidate(t).day if changed or enriched else None)
        if not changed:
            continue
        if outcome == "updated":
            await refit(store, t.txn_id)
        await review_new(store, ids, t, report)
    for b in balances:
        if await store.add_balance(b):
            report.balances_new += 1
        report.touch(b.account_id, None)
    for removed_id, account_id, at in removals:
        if await store.void_txn(removed_id, PROVIDER_REMOVED, at):
            report.txns_removed += 1
            place = await store.txn_place(removed_id)
            report.touch(account_id, place[1] if place else None)
    return report
