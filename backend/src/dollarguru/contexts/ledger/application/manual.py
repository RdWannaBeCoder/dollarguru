"""Manual accounts, balances and transactions (FR-005; docs/specs/M1.2.md §3.9).

Everything here is `source = manual`, `certainty = user_asserted`, and nothing is overwritten:
a balance correction is a new observation for the same day (the newest wins in read models), a
corrected transaction is a new row that supersedes the old one, and a removed transaction is
voided. A manual account can later gain an import or provider route (M1.1 linking keeps its
history). Callers audit each call.
"""

from __future__ import annotations

from collections.abc import Sequence, Set
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.ledger.application.accounts import (
    ACCOUNT_KINDS,
    LEVELS,
    ConflictError,
    InvalidInputError,
    LedgerStore,
    NewAccount,
    NotFoundError,
    clean_name,
)
from dollarguru.contexts.ledger.application.projection import (
    TXN_KINDS,
    ApplyReport,
    BalanceInput,
    ProjectionStore,
    TxnInput,
    review_new,
)
from dollarguru.contexts.ledger.application.versions import carry_edits
from dollarguru.core.money import Money
from dollarguru.core.provenance import Certainty, DataSource
from dollarguru.engines import dedupe

FULL_SHARE_BPS = 10_000
MAX_DESCRIPTION = 200


@dataclass(frozen=True, slots=True)
class ManualTxnRow:
    txn_id: UUID
    account_id: UUID
    source: str
    voided: bool
    superseded: bool


class ManualStore(LedgerStore, ProjectionStore, Protocol):
    async def create_manual_account(self, new: NewAccount, *, opened_on: date | None) -> None: ...
    async def me(self) -> UUID | None:
        """The signed-in person; None for a job."""
        ...

    async def add_owner(
        self, account_id: UUID, person_id: UUID, bps: int, level: str | None
    ) -> None:
        """`level`: who sees it, by this owner's choice; None: how their new accounts start."""
        ...

    async def person_ids(self) -> frozenset[UUID]: ...
    async def insert_manual_txn(self, txn: TxnInput, dedupe_key: str) -> None: ...
    async def manual_txn(self, txn_id: UUID) -> ManualTxnRow | None: ...
    async def void_txn(self, txn_id: UUID, reason: str, at: datetime) -> bool: ...


class Ids(Protocol):
    def new(self) -> UUID: ...


@dataclass(frozen=True, slots=True)
class ManualAccount:
    name: str
    kind: str
    currency: str
    subtype: str | None = None
    institution_id: UUID | None = None
    owners: Sequence[tuple[UUID, int]] = ()  # (person, basis points); must sum to 10000
    visibility: str | None = None  # None: how this person's new accounts start (M1.12 §3.1)
    opened_on: date | None = None
    opening_balance: Money | None = None
    opening_on: date | None = None
    jurisdiction: str = "CA"


def check_shares(owners: Sequence[tuple[UUID, int]], people: Set[UUID]) -> None:
    if sum(bps for _, bps in owners) != FULL_SHARE_BPS or any(bps <= 0 for _, bps in owners):
        raise InvalidInputError("owner shares are positive and add up to 100%")
    if len({p for p, _ in owners}) != len(owners):
        raise InvalidInputError("an owner appears twice")
    if not {p for p, _ in owners} <= people:
        raise InvalidInputError("an owner is not in this household")


def end_of_day(day: date) -> datetime:
    """A dated snapshot is the balance at the end of that day (UTC)."""
    return datetime.combine(day, time(23, 59, 59), tzinfo=UTC)


async def create_account(store: ManualStore, ids: Ids, spec: ManualAccount, *, today: date) -> UUID:
    if spec.kind not in ACCOUNT_KINDS:
        raise InvalidInputError(f"unknown account kind {spec.kind!r}")
    if spec.visibility is not None and spec.visibility not in LEVELS:
        raise InvalidInputError("who sees an account is shared, balance_only or private")
    me = await store.me()
    owners = spec.owners or ([(me, FULL_SHARE_BPS)] if me is not None else [])
    if owners:
        check_shares(owners, await store.person_ids())
    if spec.visibility not in {None, "shared"} and me not in {p for p, _ in owners}:
        raise InvalidInputError("only an owner can close an account to others")
    if spec.opening_balance is not None and spec.opening_balance.currency.code != spec.currency:
        raise InvalidInputError("the opening balance must be in the account's currency")
    account_id = ids.new()
    await store.create_manual_account(
        NewAccount(
            account_id=account_id,
            name=clean_name(spec.name),
            kind=spec.kind,
            subtype=spec.subtype,
            currency=spec.currency,
            jurisdiction=spec.jurisdiction,
            institution_id=spec.institution_id,
            owner_person_id=None,
        ),
        opened_on=spec.opened_on,
    )
    for person_id, bps in owners:
        mine = spec.visibility if person_id == me else "shared"
        await store.add_owner(account_id, person_id, bps, None if spec.visibility is None else mine)
    if spec.opening_balance is not None:
        on = spec.opening_on or spec.opened_on or today
        await add_balance(store, account_id, spec.opening_balance, on, today=today)
    return account_id


async def _account_currency(store: LedgerStore, account_id: UUID) -> str:
    found = await store.accounts(account_id)
    if not found:
        raise NotFoundError("no such account")
    return found[0].currency


async def add_balance(
    store: ManualStore, account_id: UUID, amount: Money, on: date, *, today: date
) -> bool:
    """A dated snapshot. A second one for the same day is a correction: both are kept."""
    if amount.currency.code != await _account_currency(store, account_id):
        raise InvalidInputError("the balance must be in the account's currency")
    if on > today:
        raise InvalidInputError("a balance cannot be dated in the future")
    return await store.add_balance(
        BalanceInput(
            account_id=account_id,
            as_of=end_of_day(on),
            current=amount,
            available=None,
            limit=None,
            source=DataSource.MANUAL,
            source_ref="manual",
            certainty=Certainty.USER_ASSERTED,
        )
    )


@dataclass(frozen=True, slots=True)
class ManualTxn:
    account_id: UUID
    posted_on: date
    amount: Money  # outflows negative
    description: str
    kind: str | None = None


async def add_transaction(
    store: ManualStore, ids: Ids, spec: ManualTxn, *, now: datetime
) -> tuple[UUID, int]:
    """Insert a manual transaction; returns its id and how many rows it is held against as a
    suspected duplicate (FR-007: it meets imported or synced rows in duplicate review)."""
    if spec.amount.currency.code != await _account_currency(store, spec.account_id):
        raise InvalidInputError("the amount must be in the account's currency")
    if spec.kind is not None and spec.kind not in TXN_KINDS:
        raise InvalidInputError(f"unknown transaction kind {spec.kind!r}")
    if spec.posted_on > now.date():
        raise InvalidInputError("a transaction cannot be dated in the future")
    description = " ".join(spec.description.split())
    if not 1 <= len(description) <= MAX_DESCRIPTION:
        raise InvalidInputError("descriptions are 1 to 200 characters")
    txn_id = ids.new()
    txn = TxnInput(
        txn_id=txn_id,
        account_id=spec.account_id,
        connection_id=None,
        raw_record_id=None,
        external_id="",
        identity=f"none|{txn_id}",  # how stored manual rows read back as candidates
        source=DataSource.MANUAL,
        certainty=Certainty.USER_ASSERTED,
        amount=spec.amount,
        description=description,
        posted_on=spec.posted_on,
        authorized_at=None,
        observed_at=now,
        kind=spec.kind,
    )
    await store.lock_ledger()
    key = dedupe.dedupe_key(txn.account_id, txn.posted_on, txn.amount, txn.description)
    await store.insert_manual_txn(txn, key)
    report = ApplyReport()
    await review_new(store, ids, txn, report)
    return txn_id, report.suspected_duplicates


async def _manual(store: ManualStore, txn_id: UUID) -> ManualTxnRow:
    row = await store.manual_txn(txn_id)
    if row is None:
        raise NotFoundError("no such transaction")
    if row.source != DataSource.MANUAL.value:
        raise ConflictError("only manual transactions can be corrected or removed here")
    if row.voided or row.superseded:
        raise ConflictError("this transaction was already corrected or removed")
    return row


async def correct_transaction(
    store: ManualStore, ids: Ids, txn_id: UUID, spec: ManualTxn, *, now: datetime
) -> UUID:
    """A corrected manual transaction is a new row; the old one is superseded, not changed."""
    old = await _manual(store, txn_id)
    if spec.account_id != old.account_id:
        raise InvalidInputError("a correction stays on the same account")
    new_id, _ = await add_transaction(store, ids, spec, now=now)
    await store.supersede(txn_id, new_id)
    await carry_edits(store, txn_id, new_id)
    return new_id


async def void_transaction(store: ManualStore, txn_id: UUID, *, now: datetime) -> None:
    await store.lock_ledger()
    await _manual(store, txn_id)
    await store.void_txn(txn_id, "manual_void", now)
