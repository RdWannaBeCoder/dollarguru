"""Ledger accounts, balances, duplicate review and data quality findings (M1.1 §3.5, §3.6, §3.9).

Everything runs on one household-scoped session (the store's); the household is never an
argument. Connectivity creates accounts for newly seen provider accounts through
`create_linked_account`; the API reads accounts and transactions through the query functions.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.ledger.application.events import Places
from dollarguru.contexts.ledger.application.versions import VersionStore, carry_edits
from dollarguru.core.money import Money
from dollarguru.engines import data_quality
from dollarguru.engines.data_quality import AccountSummary, Check, Finding
from dollarguru.engines.transfers import INVESTMENT_KINDS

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
# The `registered_plan` enum (a test compares them).
REGISTERED_PLANS = frozenset(
    {
        "RRSP", "SPOUSAL_RRSP", "TFSA", "FHSA", "RESP", "RRIF", "LIRA", "LIF", "RDSP", "DPSP",
        "401K", "IRA", "ROTH_IRA", "HSA", "529",
    }
)  # fmt: skip
# Who sees an account (the `visibility` enum), from open to strict (docs/specs/M1.12.md §3.1).
LEVELS = ("shared", "balance_only", "private")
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
    registered_plan: str | None = None
    clear_registered_plan: bool = False

    @property
    def says_what_it_is(self) -> bool:
        """A person chose the type or plan, so a guess no longer needs confirming."""
        return (
            self.kind is not None or self.registered_plan is not None or self.clear_registered_plan
        )


class LedgerStore(VersionStore, Places, Protocol):
    async def create_account(self, new: NewAccount) -> None: ...
    async def accounts_for_matching(
        self, person_id: UUID | None
    ) -> list[tuple[UUID, UUID | None, str, str, bool]]:
        """(id, institution_id, currency, kind, closed) of every account a login or file of this
        person may be joined with: none whose transactions they can't see (M1.12 §3.3)."""
        ...

    async def account_currencies(self) -> Mapping[UUID, str]: ...

    async def accounts(self, account_id: UUID | None = None) -> list[AccountRow]: ...
    async def update_account(self, account_id: UUID, patch: AccountPatch) -> bool: ...
    async def confirm_type(self, account_id: UUID, at: datetime) -> None: ...
    async def days_with_partners(self, account_id: UUID) -> tuple[date, date] | None:
        """First and last day of the account's rows and of the rows linked to them."""
        ...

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
        guessed: Mapping[UUID, str],
    ) -> list[AccountSummary]:
        """`guessed`: accounts whose type was guessed; one a person confirmed is left out."""
        ...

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
    ) -> bool:
        """False when a person dismissed this finding and its details have not changed."""
        ...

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


async def update_account(
    store: LedgerStore, account_id: UUID, patch: AccountPatch, at: datetime
) -> AccountRow:
    if patch.kind is not None and patch.kind not in ACCOUNT_KINDS:
        raise InvalidInputError(f"unknown account kind {patch.kind!r}")
    if patch.registered_plan is not None:
        if patch.registered_plan not in REGISTERED_PLANS:
            raise InvalidInputError(f"unknown registered plan {patch.registered_plan!r}")
        if patch.clear_registered_plan:
            raise InvalidInputError("set a registered plan or clear it, not both")
    if patch.nickname is not None:
        patch = replace(patch, nickname=clean_name(patch.nickname))
    before = await account(store, account_id)
    if (patch.kind or before.kind) not in INVESTMENT_KINDS:
        if patch.registered_plan is not None:
            raise InvalidInputError("only an investment or GIC account can be a registered plan")
        if before.registered_plan is not None:
            patch = replace(patch, clear_registered_plan=True)
    await store.update_account(account_id, patch)
    if patch.says_what_it_is:
        await confirm_type(store, account_id, at)
    return await account(store, account_id)


async def confirm_type(store: LedgerStore, account_id: UUID, at: datetime) -> AccountRow:
    """The account's type is right as it is: close the "we don't recognise this type" finding."""
    found = await account(store, account_id)
    await store.confirm_type(account_id, at)
    for f in await store.open_findings([account_id]):
        if f.check == Check.UNMAPPED_SUBTYPE:
            await store.set_finding_status(f.finding_id, "fixed", at)
    return found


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
    types: Mapping[UUID, str | None] | None = None,
) -> QualityReport:
    """Run the FR-325 checks on `account_ids`; keep one open finding per (account, check) and
    resolve the ones that no longer apply. A finding someone dismissed stays closed until its
    details change.

    `types`: the accounts whose type the provider reported in this run, with its type code when
    our mapping had to guess. Only for those can the run say that a type is recognised now.
    """
    if not account_ids:
        return QualityReport()
    types = types or {}
    guessed = {a: code for a, code in types.items() if code is not None}
    summaries = await store.summaries(account_ids, mismatches, closed, balances_capable, guessed)
    result = data_quality.run_checks(summaries, as_of.date())
    keep = {(a, Check.UNMAPPED_SUBTYPE.value) for a in account_ids if a not in types}
    found: list[Finding] = []
    for f in result.value:
        if await store.save_finding(f, ids.new(), result.engine_version, result.inputs_hash, as_of):
            found.append(f)
            keep.add((f.account_id, f.check.value))
    resolved = await store.resolve_findings_not_in(account_ids, keep, as_of)
    return QualityReport(len(found), resolved, result.engine_version, found)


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
