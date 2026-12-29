"""Ports for connecting a provider through its own sign-in flow (docs/specs/M1.3.md §3.3)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from dollarguru.core.secrets import SecretValue

LINK_STATUSES = frozenset(
    {"pending", "ready", "exchanging", "done", "duplicate", "failed", "expired", "exited"}
)
FINAL_STATUSES = frozenset({"done", "duplicate", "failed", "expired", "exited"})


@dataclass(frozen=True, slots=True)
class LinkAccount:
    """One account as Link's success metadata lists it. Never a full account number."""

    external_id: str
    name: str
    mask: str | None
    type: str | None
    subtype: str | None


@dataclass(frozen=True, slots=True)
class LinkEvent:
    """One step inside the provider's own screens, as the app reported it. Codes only: never a
    credential, an account, a search term or the provider's message."""

    name: str  # OPEN, TRANSITION_VIEW, SUBMIT_CREDENTIALS, ERROR, EXIT, ...
    at: datetime
    view: str | None = None
    error_code: str | None = None
    mfa_type: str | None = None


@dataclass(frozen=True, slots=True)
class LinkDiagnostics:
    """What identifies an attempt to the provider's support, and where it stopped."""

    provider_session_id: str | None = None
    provider_request_id: str | None = None
    exit_status: str | None = None
    institution_ext_id: str | None = None


@dataclass(frozen=True, slots=True)
class LinkSessionRow:
    session_id: UUID
    user_id: UUID
    person_id: UUID | None
    adapter: str
    mode: str  # create | update
    connection_id: UUID | None
    status: str
    link_token: str | None
    public_token_sealed: bytes | None
    institution_ext_id: str | None
    institution_name: str | None
    accounts: tuple[LinkAccount, ...]
    error_code: str | None
    created_at: datetime
    expires_at: datetime
    completed_at: datetime | None


@dataclass(frozen=True, slots=True)
class Quota:
    provider: str
    environment: str
    item_cap: int  # 0: no cap
    items_created: int
    worker_ready: bool = False  # a worker holding this environment's keys has started

    @property
    def remaining(self) -> int | None:
        return None if self.item_cap == 0 else max(self.item_cap - self.items_created, 0)


@dataclass(frozen=True, slots=True)
class NewProviderConnection:
    connection_id: UUID
    consent_id: UUID
    adapter: str
    institution_id: UUID | None
    person_id: UUID | None
    display_name: str
    item_ref: str  # keyed hash of the provider's Item id
    meta: Mapping[str, object]
    consent_scope: Mapping[str, object]
    at: datetime


class LinkStore(Protocol):
    async def create(
        self,
        session_id: UUID,
        *,
        user_id: UUID,
        person_id: UUID | None,
        adapter: str,
        mode: str,
        connection_id: UUID | None,
        expires_at: datetime,
    ) -> None: ...
    async def get(self, session_id: UUID, *, lock: bool = False) -> LinkSessionRow | None: ...
    async def ready(self, session_id: UUID, token: str, expires_at: datetime) -> bool: ...
    async def complete(
        self,
        session_id: UUID,
        *,
        sealed: bytes,
        institution_ext_id: str | None,
        institution_name: str | None,
        accounts: Sequence[LinkAccount],
    ) -> bool: ...
    async def finish(
        self,
        session_id: UUID,
        status: str,
        at: datetime,
        *,
        error_code: str | None = None,
        connection_id: UUID | None = None,
    ) -> bool: ...
    async def diagnose(self, session_id: UUID, found: LinkDiagnostics) -> None: ...
    async def add_events(self, session_id: UUID, events: Sequence[LinkEvent]) -> bool: ...
    async def expire(self, at: datetime, keep_after: datetime) -> int: ...
    async def quota(self, provider: str, environment: str) -> Quota | None: ...
    async def count_item(self, provider: str, environment: str, at: datetime) -> int | None: ...
    async def live_item(
        self, adapter: str, person_id: UUID | None, institution_ext_id: str
    ) -> UUID | None: ...
    async def institution_for(
        self, adapter: str, ext_id: str | None, name: str | None
    ) -> UUID | None: ...
    async def person_of_user(self, user_id: UUID) -> UUID | None: ...
    async def create_connection(self, new: NewProviderConnection) -> UUID: ...
    async def revoke_consent(self, connection_id: UUID, at: datetime) -> bool: ...
    async def mark_reauthed(self, connection_id: UUID, at: datetime) -> bool: ...


@dataclass(frozen=True, slots=True)
class IssuedToken:
    token: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class NewItem:
    access_token: SecretValue
    item_id: str


class ProviderLinkError(Exception):
    """The provider refused a link step. `code` is ours or the provider's short code."""

    def __init__(self, code: str, *, item_limit: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.item_limit = item_limit


class Linker(Protocol):
    """The provider side of a link (Plaid in M1.3). Worker only: it holds the provider secret."""

    @property
    def adapter(self) -> str: ...
    @property
    def environment(self) -> str: ...
    async def link_token(
        self, client_user_id: str, access_token: SecretValue | None
    ) -> IssuedToken: ...
    async def exchange(self, public_token: SecretValue) -> NewItem: ...
    async def remove(self, access_token: SecretValue) -> None: ...


class CredentialStoreLike(Protocol):
    async def read(self, household_id: UUID, connection_id: UUID) -> SecretValue | None: ...
    async def write(self, household_id: UUID, connection_id: UUID, secret: SecretValue) -> None: ...
    async def forget(self, household_id: UUID, connection_id: UUID) -> bool: ...
