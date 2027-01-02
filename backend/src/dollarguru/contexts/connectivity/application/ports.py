"""What the connectivity services need from the outside (docs/specs/M1.1.md §3.4).

The services never open a database session. Process wiring (`entrypoints/`) builds a
`Workspace` whose `tx()` opens one household-scoped transaction and hands back the stores bound
to it: connectivity's own tables, the ledger's application port and the household's data keys.
Credentials come from a separate `CredentialReader`, backed by the dg_cred role, so the API
process (dg_app only) can never read a provider token.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.connectivity.domain.adapter import SourceAdapter
from dollarguru.contexts.ledger.application.manual import ManualStore
from dollarguru.contexts.platform.application.audit import AuditStore
from dollarguru.contexts.platform.application.fx import FxReadStore
from dollarguru.contexts.platform.application.keys import HouseholdKeys
from dollarguru.core.clock import Clock
from dollarguru.core.secrets import SecretValue
from dollarguru.engines.connection_health import ConnStatus, ErrorCode, HealthState


@dataclass(frozen=True, slots=True)
class ConnectionRow:
    connection_id: UUID
    household_id: UUID
    institution_id: UUID | None
    institution_name: str | None
    institution_country: str | None
    person_id: UUID | None
    adapter: str
    display_name: str | None
    status: ConnStatus
    status_since: datetime
    first_failure_at: datetime | None
    failure_count: int
    cursor: str | None
    last_success_at: datetime | None
    last_error_code: str | None
    next_sync_at: datetime | None
    consent_revoked: bool
    has_credential_ref: bool

    @property
    def health(self) -> HealthState:
        return HealthState(
            self.status, self.status_since, self.first_failure_at, self.failure_count
        )

    @property
    def error(self) -> ErrorCode | None:
        try:
            return ErrorCode(self.last_error_code) if self.last_error_code else None
        except ValueError:  # a legacy provider code (seeded rows); treat as unknown
            return ErrorCode.PROVIDER_ERROR


@dataclass(frozen=True, slots=True)
class LinkRow:
    connection_id: UUID
    external_account_id: str
    account_id: UUID
    mask: str | None
    invert_amounts: bool
    history_from: date | None
    unlinked_at: datetime | None
    role: str = "primary"  # `secondary`: stored, not projected (joint account, M1.3 §3.6)


@dataclass(frozen=True, slots=True)
class RawRow:
    raw_id: UUID
    kind: str
    external_id: str
    payload_enc: bytes
    key_version: int
    received_at: datetime


@dataclass(frozen=True, slots=True)
class RunRow:
    run_id: UUID
    connection_id: UUID
    trigger: str
    started_at: datetime
    finished_at: datetime | None
    outcome: str | None
    error_code: str | None
    counts: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class SuggestionRow:
    suggestion_id: UUID
    connection_id: UUID
    external_account_id: str
    new_account_id: UUID
    candidate_account_id: UUID
    status: str


@dataclass(frozen=True, slots=True)
class NoticeRow:
    notice_id: UUID
    institution_id: UUID
    severity: str
    title: str
    body: str
    starts_at: datetime
    ends_at: datetime | None


class ConnectivityStore(Protocol):
    async def connection(
        self, connection_id: UUID, *, lock: bool = False
    ) -> ConnectionRow | None: ...

    async def connections(self) -> list[ConnectionRow]: ...
    async def may_manage(self, connection_id: UUID) -> bool:
        """The signed-in person's own login, or that of someone who can't sign in."""
        ...

    async def start_run(
        self,
        run_id: UUID,
        connection_id: UUID,
        trigger: str,
        cursor_before: str | None,
        adapter_version: str,
        at: datetime,
    ) -> None: ...
    async def finish_run(
        self,
        run_id: UUID,
        *,
        outcome: str,
        counts: Mapping[str, int],
        cursor_after: str | None,
        error_code: str | None,
        error_detail: str | None,
        at: datetime,
        results: Mapping[str, str] | None = None,
    ) -> None: ...
    async def product_results(self, connection_id: UUID) -> dict[str, tuple[str, datetime]]:
        """How each optional provider call last answered, and when (codes only)."""
        ...

    async def runs(self, connection_id: UUID, limit: int) -> list[RunRow]: ...
    async def running(self) -> frozenset[UUID]:
        """Connections with a run that has started and not finished."""
        ...

    async def last_started(self, connection_id: UUID) -> datetime | None: ...
    async def links(self, connection_id: UUID | None = None) -> list[LinkRow]: ...
    async def link_adapters(self) -> list[tuple[UUID, str | None, str, bool]]:
        """(account_id, mask, adapter, shadowable) for every live link in the household.

        `shadowable`: the link's connection is not disabled and not a statement route, so a
        new route of the same adapter becomes a secondary link (M1.3 §3.6)."""
        ...

    async def set_role(self, connection_id: UUID, external_account_id: str, role: str) -> bool: ...
    async def demote_others(self, account_id: UUID, connection_id: UUID) -> list[UUID]:
        """Make every other live primary link of the account secondary; their connections."""
        ...

    async def add_link(
        self,
        connection_id: UUID,
        external_account_id: str,
        account_id: UUID,
        *,
        mask: str | None,
        name: str,
        history_from: date | None,
        role: str = "primary",
    ) -> None: ...
    async def touch_link(
        self,
        connection_id: UUID,
        external_account_id: str,
        *,
        mask: str | None,
        name: str,
        history_from: date | None,
    ) -> None: ...
    async def relink(
        self, connection_id: UUID, external_account_id: str, account_id: UUID
    ) -> bool: ...

    async def set_invert(self, account_id: UUID, invert: bool) -> list[UUID]:
        """Set `invert_amounts` on every live link of the account; returns their connections."""
        ...

    async def unlink_all(self, connection_id: UUID, at: datetime) -> int: ...
    async def add_suggestion(
        self,
        suggestion_id: UUID,
        connection_id: UUID,
        external_account_id: str,
        new_account_id: UUID,
        candidate_account_id: UUID,
    ) -> bool: ...
    async def suggestions(self, connection_id: UUID | None = None) -> list[SuggestionRow]: ...
    async def suggestion(self, suggestion_id: UUID) -> SuggestionRow | None: ...
    async def decide_suggestion(self, suggestion_id: UUID, status: str, at: datetime) -> bool: ...
    async def insert_raw(  # noqa: PLR0913 - one column each, the last keyword-only
        self,
        raw_id: UUID,
        connection_id: UUID,
        run_id: UUID | None,
        kind: str,
        external_id: str,
        payload_enc: bytes,
        payload_hash: str,
        key_version: int,
        *,
        import_batch_id: UUID | None = None,
    ) -> bool:
        """False when the identical record is already stored (INV-04)."""
        ...

    async def raw_records(
        self, connection_id: UUID, after: tuple[datetime, UUID] | None, limit: int
    ) -> list[RawRow]: ...
    async def set_cursor(self, connection_id: UUID, cursor: str | None) -> None: ...
    async def save_health(
        self,
        connection_id: UUID,
        state: HealthState,
        *,
        last_success_at: datetime | None,
        last_error_code: str | None,
        next_sync_at: datetime | None,
    ) -> None: ...
    async def set_next_sync(self, connection_id: UUID, at: datetime | None) -> None: ...
    async def notices(self, institution_ids: Sequence[UUID], at: datetime) -> list[NoticeRow]: ...
    async def institution_routing(self, institution_id: UUID) -> list[str]: ...
    async def emit(self, type: str, aggregate_id: UUID, payload: Mapping[str, object]) -> None: ...


class LedgerPort(ManualStore, Protocol):
    """The ledger's application-level store, as the connectivity services use it (accounts,
    projection and, since M1.2, manual entry)."""


class Tx(Protocol):
    @property
    def store(self) -> ConnectivityStore: ...
    @property
    def ledger(self) -> LedgerPort: ...
    @property
    def keys(self) -> HouseholdKeys: ...
    @property
    def fx(self) -> FxReadStore: ...
    @property
    def audit(self) -> AuditStore: ...
    @property
    def jobs(self) -> JobDeferrer:
        """Defers jobs inside this transaction (they start only if it commits)."""
        ...


class Ids(Protocol):
    def new(self) -> UUID: ...


class CredentialReader(Protocol):
    async def read(self, household_id: UUID, connection_id: UUID) -> SecretValue | None: ...


class JobDeferrer(Protocol):
    async def sync(self, household_id: UUID, connection_id: UUID, trigger: str) -> int | None:
        """Queue a sync run; None when one is already queued for the connection."""
        ...

    async def reproject(
        self, household_id: UUID, connection_id: UUID, *, since: datetime | None = None
    ) -> int | None: ...
    async def followup(self, household_id: UUID, connection_id: UUID, at: datetime) -> int | None:
        """A `followup` sync not before `at` (after a manual provider refresh)."""
        ...

    async def forget_credential(self, household_id: UUID, connection_id: UUID) -> int | None: ...


class Workspace(Protocol):
    @property
    def clock(self) -> Clock: ...
    @property
    def ids(self) -> Ids: ...

    def tx(self, household_id: UUID) -> AbstractAsyncContextManager[Tx]: ...
    def adapter(self, kind: str) -> SourceAdapter | None: ...
