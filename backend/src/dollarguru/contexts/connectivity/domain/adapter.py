"""The source adapter contract (ADR-006 as built; docs/specs/M1.1.md §3.1).

An adapter is the only code that knows a provider's wire format. It fetches pages of raw items
(stored encrypted, append-only) and projects one raw item into ledger facts. `project` is pure:
re-projection after a parser fix, a sign fix or a repair must give the same facts for the same
raw item, so transaction ids and the annotations keyed on them survive.

Adapters never move money (INV-10): the protocol has no write operation, and the money-movement
check rejects payment or transfer scopes in any adapter.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from dollarguru.core.money import Money
from dollarguru.core.provenance import Certainty
from dollarguru.core.secrets import SecretValue
from dollarguru.engines.connection_health import ErrorCode

# Raw kinds an adapter may produce (raw_record.kind check in 0008_connectivity; `liability`
# added by 0010_plaid for Plaid's credit, mortgage and student loan details, projected in M2.4).
RAW_KINDS = frozenset(
    {
        "txn",
        "balance",
        "holding",
        "activity",
        "liability",
        "statement_line",
        "email_alert",
        "wallet_tap",
    }
)
MAX_ERROR_DETAIL = 500


class Capability(StrEnum):
    TXNS = "txns"
    BALANCES = "balances"
    HOLDINGS = "holdings"
    LIABILITY_DETAILS = "liability_details"
    STATEMENTS = "statements"


class RepairKind(StrEnum):
    RETRY = "retry"  # transient: try again (now, or after the backoff)
    RELINK = "relink"  # the user signs in to the provider again (Plaid Link update mode, M1.3)
    IMPORT_FALLBACK = "import_fallback"  # upload a statement instead (FR-326, M1.2)
    CONTACT_INSTITUTION = "contact_institution"  # nothing we can do from here


@dataclass(frozen=True, slots=True)
class RepairAction:
    kind: RepairKind
    reason: str  # plain words for the app; never a raw provider message
    params: Mapping[str, str] = field(default_factory=dict[str, str])


@dataclass(frozen=True, slots=True)
class AccountSeen:
    """A provider account as the adapter reports it. Never carries a full account number."""

    external_account_id: str
    name: str
    kind: str  # an account_kind value (adapter's best guess; the user may change it)
    currency: str
    mask: str | None = None  # last digits only
    subtype: str | None = None
    history_from: date | None = None  # earliest transaction the provider can return (FR-004)
    closed: bool = False  # provider reports the account closed or paid off
    registered_plan: str | None = None  # a registered_plan value (TFSA, RRSP, ...), if known
    # False: `kind` is a guess from a provider type we don't map (M1.4 §3.1). None: the source
    # reports no type of its own (a statement).
    type_known: bool | None = None


@dataclass(frozen=True, slots=True)
class RawItem:
    kind: str
    external_id: str
    payload: Mapping[str, object]  # JSON-safe; stored encrypted, never logged
    observed_at: datetime
    batch_id: UUID | None = None  # the statement import that brought it (file adapter only)


@dataclass(frozen=True, slots=True)
class FetchPage:
    items: Sequence[RawItem]
    accounts: Sequence[AccountSeen]
    cursor: str | None  # resume after this page; committed with it (NFR-034)
    # Something the run could not read but went on without: codes only, kept on the sync run.
    note: str | None = None
    # How each optional provider call answered: "OK" or the provider's error code (M1.4 §3.3).
    results: Mapping[str, str] = field(default_factory=dict[str, str])


@dataclass(frozen=True, slots=True)
class FetchContext:
    household_id: UUID
    connection_id: UUID
    credential: SecretValue | None
    as_of: datetime
    trigger: str | None = None  # why the run started; Plaid refreshes on a manual sync (M1.3)


@dataclass(frozen=True, slots=True)
class TxnFact:
    external_account_id: str
    external_id: str
    amount: Money  # in the account's currency; outflows negative
    description: str
    posted_on: date | None  # None while pending
    authorized_at: datetime | None = None
    pending_ref: str | None = None  # the provider's pending id this posted row replaces
    original_amount: Money | None = None  # foreign-currency charge before conversion
    fx_rate: Decimal | None = None
    kind: str | None = None  # a txn_kind hint; the ledger falls back on the sign
    certainty: Certainty = Certainty.REPORTED
    # What the provider says about the row, for categorization (M1.8 §3.2). `description` stays
    # what duplicate detection compares.
    bank_description: str | None = None  # the bank's own wording
    provider_merchant: str | None = None
    provider_category: str | None = None  # the provider's own code
    provider_confidence: str | None = None


@dataclass(frozen=True, slots=True)
class BalanceFact:
    external_account_id: str
    as_of: datetime
    current: Money
    available: Money | None = None
    limit: Money | None = None
    certainty: Certainty = Certainty.REPORTED
    source_ref: str | None = None  # default "<connection>|<external account>"


@dataclass(frozen=True, slots=True)
class TxnRemoval:
    """The provider withdrew a transaction it sent before (Plaid's `removed`, M1.3).

    The ledger voids the row with the same stable id instead of deleting it, so its history and
    any annotations stay (append-only facts, CLAUDE.md #5).
    """

    external_account_id: str
    external_id: str


type LedgerFact = TxnFact | BalanceFact | TxnRemoval


class AdapterError(Exception):
    """A normalised provider failure. `detail` is redacted text for sync_run.error_detail."""

    def __init__(self, code: ErrorCode, detail: str = "") -> None:
        super().__init__(code.value)
        self.code = code
        self.detail = detail[:MAX_ERROR_DETAIL]


class SourceAdapter(Protocol):
    @property
    def kind(self) -> str: ...  # connection.adapter value it serves
    @property
    def version(self) -> str: ...  # bump when project() output changes
    @property
    def capabilities(self) -> frozenset[Capability]: ...
    @property
    def min_refresh(self) -> timedelta: ...

    def fetch(self, ctx: FetchContext, cursor: str | None) -> AsyncIterator[FetchPage]:
        """Pages after `cursor` (None: from the start). Raises AdapterError."""
        ...

    def repair(self, error: ErrorCode | None) -> RepairAction: ...

    def project(self, item: RawItem) -> Sequence[LedgerFact]:
        """Pure: the same item always gives the same facts."""
        ...


def default_repair(error: ErrorCode | None) -> RepairAction:
    """The repair most adapters offer for each error (an adapter may refine it)."""
    match error:
        case ErrorCode.AUTH_REQUIRED | ErrorCode.MFA_REQUIRED:
            return RepairAction(RepairKind.RELINK, "Sign in to your bank again to resume syncing.")
        case ErrorCode.CONSENT_REVOKED:
            return RepairAction(RepairKind.RELINK, "Access was withdrawn. Connect it again.")
        case ErrorCode.BAD_DATA:
            return RepairAction(
                RepairKind.IMPORT_FALLBACK,
                "The bank sent data we could not read. Import a statement instead.",
            )
        case ErrorCode.INSTITUTION_DOWN:
            return RepairAction(
                RepairKind.RETRY, "The bank's connection is down. We will keep retrying."
            )
        case _:
            return RepairAction(RepairKind.RETRY, "Try again.")
