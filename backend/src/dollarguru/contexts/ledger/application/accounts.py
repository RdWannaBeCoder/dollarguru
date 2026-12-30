"""Ledger accounts, balances, duplicate review and data quality findings (M1.1 §3.5, §3.6, §3.9).

Everything runs on one household-scoped session (the store's); the household is never an
argument. Connectivity creates accounts for newly seen provider accounts through
`create_linked_account`; the API reads accounts and transactions through the query functions.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.ledger.application.events import Places
from dollarguru.contexts.ledger.application.versions import VersionStore, carry_edits
from dollarguru.core.money import Money
from dollarguru.engines import data_quality
from dollarguru.engines.data_quality import AccountSummary, Finding

ACCOUNT_KINDS = frozenset(
    {
        "depository",
        "credit_card",
        "line_of_credit",
        "loan",
        "mortgage",
        "investment",
        "fixed_income_holder",
        "property",
        "cash",
        "other_asset",
        "other_liability",
    }
)
LIABILITY_KINDS = frozenset(
    {"credit_card", "line_of_credit", "loan", "mortgage", "other_liability"}
)


class LedgerError(Exception):
    code = "ledger_error"
    status = 400


class NotFoundError(LedgerError):
    code = "not_found"
    status = 404


class InvalidInputError(LedgerError):
    code = "invalid_input"
    status = 422


class ConflictError(LedgerError):
    code = "conflict"
    status = 409


def side(kind: str) -> str:
    """FR-002: liabilities display as negative and are subtracted in net worth."""
    return "liability" if kind in LIABILITY_KINDS else "asset"


@dataclass(frozen=True, slots=True)
class NewAccount:
    account_id: UUID
    name: str
    kind: str
    subtype: str | None
    currency: str
    jurisdiction: str
    institution_id: UUID | None
    owner_person_id: UUID | None
    registered_plan: str | None = None  # a registered_plan enum value (TFSA, RRSP, ...)


@dataclass(frozen=True, slots=True)
class AccountRow:
    account_id: UUID
    name: str
    nickname: str | None
    kind: str
    subtype: str | None
    registered_plan: str | None
    currency: str
    institution_id: UUID | None
    status: str
    visibility: str
    balance: Money | None
    balance_as_of: datetime | None
    available: Money | None


@dataclass(frozen=True, slots=True)
class TxnRow:
    txn_id: UUID
    account_id: UUID
    posted_on: date | None
    authorized_at: datetime | None
    amount: Money
    description: str
    kind: str
    source: str
    certainty: str
    superseded_by: UUID | None
    duplicate_review: str | None  # "pending" | "confirmed" | "dismissed"
    duplicate_review_id: UUID | None


@dataclass(frozen=True, slots=True)
class FindingRow:
    finding_id: UUID
    account_id: UUID
    check: str
    detail: Mapping[str, object]
    status: str
    first_seen_at: datetime

    @property
    def fixable(self) -> bool:
        return self.check in data_quality.FIXABLE


@dataclass(frozen=True, slots=True)
class ReviewRow:
    review_id: UUID
    txn_id: UUID
    duplicate_of_txn_id: UUID
    status: str


@dataclass(frozen=True, slots=True)
class AccountPatch:
    nickname: str | None = None
    clear_nickname: bool = False
    kind: str | None = None
    subtype: str | None = None
    hidden: bool | None = None


class LedgerStore(VersionStore, Places, Protocol):
    async def create_account(self, new: NewAccount) -> None: ...
    async def accounts_for_matching(self) -> list[tuple[UUID, UUID | None, str, str, bool]]:
        """(id, institution_id, currency, kind, closed) for every account."""
        ...

    async def accounts(self, account_id: UUID | None = None) -> list[AccountRow]: ...
    async def update_account(self, account_id: UUID, patch: AccountPatch) -> bool: ...
    async def transactions(
        self,
        account_id: UUID,
        before: tuple[date | None, UUID] | None,
        limit: int,
        superseded: bool,
    ) -> list[TxnRow]: ...
    async def summaries(
        self,
        account_ids: Sequence[UUID],
        mismatches: Mapping[UUID, int],
        closed: frozenset[UUID],
        balances_capable: frozenset[UUID],
    ) -> list[AccountSummary]: ...
    async def open_findings(
        self, account_ids: Sequence[UUID] | None = None
    ) -> list[FindingRow]: ...
    async def save_finding(
        self,
        finding: Finding,
        finding_id: UUID,
        engine_version: str,
        inputs_hash: str,
        at: datetime,
    ) -> None: ...
    async def resolve_findings_not_in(
        self, account_ids: Sequence[UUID], keep: set[tuple[UUID, str]], at: datetime
    ) -> int: ...
    async def finding(self, finding_id: UUID) -> FindingRow | None: ...
    async def set_finding_status(self, finding_id: UUID, status: str, at: datetime) -> bool: ...
    async def review(self, review_id: UUID) -> ReviewRow | None: ...
    async def decide_review(
        self, review_id: UUID, status: str, actor: str, at: datetime
    ) -> bool: ...
    async def supersede(self, pending_id: UUID, posted_id: UUID) -> bool: ...
    async def pending_reviews(self) -> list[ReviewRow]: ...


class Ids(Protocol):
    def new(self) -> UUID: ...


def clean_name(name: str) -> str:
    cleaned = " ".join(name.split())
    if not 1 <= len(cleaned) <= 120:  # noqa: PLR2004 - display limit
        raise InvalidInputError("names are 1 to 120 characters")
    return cleaned


async def create_linked_account(store: LedgerStore, new: NewAccount) -> None:
    if new.kind not in ACCOUNT_KINDS:
        raise InvalidInputError(f"unknown account kind {new.kind!r}")
    await store.create_account(new)


async def update_account(store: LedgerStore, account_id: UUID, patch: AccountPatch) -> AccountRow:
    if patch.kind is not None and patch.kind not in ACCOUNT_KINDS:
        raise InvalidInputError(f"unknown account kind {patch.kind!r}")
    if patch.nickname is not None:
        patch = AccountPatch(
            clean_name(patch.nickname),
            patch.clear_nickname,
            patch.kind,
            patch.subtype,
            patch.hidden,
        )
    if not await store.update_account(account_id, patch):
        raise NotFoundError("no such account")
    found = await store.accounts(account_id)
    return found[0]


async def account(store: LedgerStore, account_id: UUID) -> AccountRow:
    found = await store.accounts(account_id)
    if not found:
        raise NotFoundError("no such account")
    return found[0]


@dataclass(slots=True)
class QualityReport:
    open: int = 0
    resolved: int = 0
    engine_version: str = data_quality.ENGINE_VERSION
    findings: list[Finding] = field(default_factory=list[Finding])


async def check_quality(
    store: LedgerStore,
    ids: Ids,
    account_ids: Sequence[UUID],
    *,
    as_of: datetime,
    mismatches: Mapping[UUID, int],
    closed: frozenset[UUID],
    balances_capable: frozenset[UUID],
) -> QualityReport:
    """Run the FR-325 checks on `account_ids`; keep one open finding per (account, check) and
    resolve the ones that no longer apply."""
    if not account_ids:
        return QualityReport()
    summaries = await store.summaries(account_ids, mismatches, closed, balances_capable)
    result = data_quality.run_checks(summaries, as_of.date())
    keep: set[tuple[UUID, str]] = set()
    for f in result.value:
        await store.save_finding(f, ids.new(), result.engine_version, result.inputs_hash, as_of)
        keep.add((f.account_id, f.check.value))
    resolved = await store.resolve_findings_not_in(account_ids, keep, as_of)
    return QualityReport(len(result.value), resolved, result.engine_version, result.value)


async def decide_duplicate(
    store: LedgerStore, review_id: UUID, *, confirm: bool, actor: str, at: datetime
) -> ReviewRow:
    """FR-007: confirming supersedes the newer row by the older; dismissing releases it."""
    review = await store.review(review_id)
    if review is None:
        raise NotFoundError("no such duplicate review")
    if review.status != "pending":
        raise ConflictError("this duplicate was already decided")
    await store.lock_ledger()
    status = "confirmed" if confirm else "dismissed"
    await store.decide_review(review_id, status, actor, at)
    if confirm:
        await store.supersede(review.txn_id, review.duplicate_of_txn_id)
        await carry_edits(store, review.txn_id, review.duplicate_of_txn_id)
    return ReviewRow(review.review_id, review.txn_id, review.duplicate_of_txn_id, status)


async def resolve_finding(
    store: LedgerStore, finding_id: UUID, *, status: str, at: datetime
) -> FindingRow:
    found = await store.finding(finding_id)
    if found is None:
        raise NotFoundError("no such finding")
    if found.status != "open":
        raise ConflictError("this finding is already resolved")
    if status == "fixed" and not found.fixable:
        raise ConflictError("this finding has no automatic fix; it can only be dismissed")
    await store.set_finding_status(finding_id, status, at)
    return FindingRow(
        found.finding_id, found.account_id, found.check, found.detail, status, found.first_seen_at
    )
