"""Connect a bank through the provider's own sign-in (Plaid Link; docs/specs/M1.3.md §3.3, §3.5).

The handshake runs through the worker, because only the worker holds Plaid's secret and can
read access tokens (Q3):

1. API `start`: record a `link_session` (pending) and queue `create_link_token`.
2. Worker `issue_token`: Plaid link token (update mode: for the connection's Item) -> ready.
3. App opens Link; on success the API `complete`s: the public token is sealed to the worker's
   intake key (the API can't open it) and `complete_link` is queued.
4. Worker `finish_link`: duplicate guard, exchange, new connection + consent + credential,
   count the Item, queue the first sync. Update mode: the connection is healthy again; sync.

The free Trial allows 10 Items per Plaid team, ever. DollarGuru warns but never stops a link at
the cap: Plaid refuses, and the session ends `failed` with `item_limit` (Rahul's Q5 decision).
"""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.connectivity.application.health import (
    ConflictError,
    InvalidInputError,
    NotFoundError,
)
from dollarguru.contexts.connectivity.application.link_ports import (
    CredentialStoreLike,
    LinkAccount,
    LinkDiagnostics,
    Linker,
    LinkEvent,
    LinkSessionRow,
    LinkStore,
    NewProviderConnection,
    ProviderLinkError,
    Quota,
)
from dollarguru.contexts.connectivity.application.ports import ConnectivityStore, Ids
from dollarguru.contexts.platform.application.audit import AuditEntry, AuditStore, record
from dollarguru.contexts.platform.application.keys import (
    HouseholdKeys,
    KeyPurpose,
    intake_seal,
    row_aad,
)
from dollarguru.core.clock import Clock
from dollarguru.core.secrets import SecretValue
from dollarguru.engines.connection_health import ConnStatus

SESSION_TTL = timedelta(minutes=30)  # Plaid's public token lives 30 minutes too
KEEP_FINISHED = timedelta(days=7)  # finished handshakes, for the console's outcome counts
WARN_FROM = 8  # "N of 10 used": the app warns from here (§3.5)
ADAPTERS = frozenset({"plaid"})
MAX_ACCOUNTS = 50  # Link's metadata for one login; more is a malformed request


class LinkUnavailableError(Exception):
    """Linking can't start: the provider isn't configured, or no worker is ready."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class IntakeKeys(Protocol):
    async def intake_key(self) -> tuple[int, bytes] | None: ...


class LinkJobs(Protocol):
    async def link_token(self, household_id: UUID, session_id: UUID) -> int | None: ...
    async def complete_link(self, household_id: UUID, session_id: UUID) -> int | None: ...
    async def sync(self, household_id: UUID, connection_id: UUID, trigger: str) -> int | None: ...


class LinkTx(Protocol):
    @property
    def linking(self) -> LinkStore: ...
    @property
    def store(self) -> ConnectivityStore: ...
    @property
    def imports(self) -> IntakeKeys: ...
    @property
    def keys(self) -> HouseholdKeys: ...
    @property
    def audit(self) -> AuditStore: ...
    @property
    def jobs(self) -> LinkJobs: ...


class LinkWorkspace(Protocol):
    @property
    def clock(self) -> Clock: ...
    @property
    def ids(self) -> Ids: ...

    def tx(self, household_id: UUID) -> AbstractAsyncContextManager[LinkTx]: ...


class IntakeOpener(Protocol):
    def open(self, sealed: bytes, aad: bytes) -> bytes: ...


def session_aad(household_id: UUID, session_id: UUID) -> bytes:
    """Binds a sealed public token to its session row (copied elsewhere, it won't open)."""
    return row_aad("link_session", household_id, session_id)


async def _audit(tx: LinkTx, actor: str, action: str, target: UUID, **meta: str) -> None:
    await record(tx.audit, AuditEntry(actor, action, "link_session", str(target), meta=meta))


@dataclass(frozen=True, slots=True)
class Started:
    session: LinkSessionRow
    quota: Quota | None


# ================================================================== API side


async def start(
    ws: LinkWorkspace,
    household_id: UUID,
    *,
    user_id: UUID,
    adapter: str,
    mode: str,
    connection_id: UUID | None,
    environment: str | None,
    actor: str,
) -> Started:
    if adapter not in ADAPTERS:
        raise InvalidInputError(f"linking is not available for {adapter!r}")
    if environment is None:
        raise LinkUnavailableError("provider_unavailable", "Plaid is not configured on this server")
    if mode not in {"create", "update"}:
        raise InvalidInputError("mode must be create or update")
    if (mode == "update") != (connection_id is not None):
        raise InvalidInputError("update mode needs a connection_id, create mode none")
    now = ws.clock.now()
    session_id = ws.ids.new()
    async with ws.tx(household_id) as tx:
        await tx.linking.expire(now, now - KEEP_FINISHED)
        if connection_id is not None:
            conn = await tx.store.connection(connection_id)
            if conn is None:
                raise NotFoundError("no such connection")
            if conn.adapter != adapter:
                raise InvalidInputError("this connection is not a Plaid connection")
            if conn.status is ConnStatus.DISABLED:
                raise ConflictError("this connection is disconnected; connect the bank again")
        person = await tx.linking.person_of_user(user_id)
        await tx.linking.create(
            session_id,
            user_id=user_id,
            person_id=person,
            adapter=adapter,
            mode=mode,
            connection_id=connection_id,
            expires_at=now + SESSION_TTL,
        )
        await tx.jobs.link_token(household_id, session_id)
        quota = await tx.linking.quota(adapter, environment)
        await _audit(tx, actor, "link.start", session_id, adapter=adapter, mode=mode)
        row = await tx.linking.get(session_id)
    if row is None:  # pragma: no cover - just inserted in the same transaction
        raise NotFoundError("no such link session")
    return Started(row, quota)


async def session(
    ws: LinkWorkspace, household_id: UUID, session_id: UUID, *, user_id: UUID
) -> LinkSessionRow:
    """The session as its opener sees it (another member's session is not found)."""
    async with ws.tx(household_id) as tx:
        await tx.linking.expire(ws.clock.now(), ws.clock.now() - KEEP_FINISHED)
        row = await tx.linking.get(session_id)
    if row is None or row.user_id != user_id:
        raise NotFoundError("no such link session")
    return row


async def complete(  # noqa: PLR0913 - Link's success metadata
    ws: LinkWorkspace,
    household_id: UUID,
    session_id: UUID,
    *,
    user_id: UUID,
    public_token: SecretValue,
    institution_ext_id: str | None,
    institution_name: str | None,
    accounts: Sequence[LinkAccount],
    actor: str,
) -> LinkSessionRow:
    if len(accounts) > MAX_ACCOUNTS:
        raise InvalidInputError("too many accounts")
    async with ws.tx(household_id) as tx:
        row = await tx.linking.get(session_id, lock=True)
        if row is None or row.user_id != user_id:
            raise NotFoundError("no such link session")
        if row.status != "ready":
            raise ConflictError(f"this link session is {row.status}")
        if row.expires_at <= ws.clock.now():
            raise ConflictError("this link session expired; start again")
        key = await tx.imports.intake_key()
        if key is None:
            raise LinkUnavailableError("worker_unavailable", "the worker is not ready")
        version, public_key = key
        sealed = bytes([version]) + intake_seal(
            public_key, public_token.reveal().encode(), session_aad(household_id, session_id)
        )
        await tx.linking.complete(
            session_id,
            sealed=sealed,
            institution_ext_id=institution_ext_id,
            institution_name=institution_name,
            accounts=accounts,
        )
        await tx.jobs.complete_link(household_id, session_id)
        await _audit(tx, actor, "link.complete", session_id, accounts=str(len(accounts)))
        done = await tx.linking.get(session_id)
    if done is None:  # pragma: no cover
        raise NotFoundError("no such link session")
    return done


async def exit_session(
    ws: LinkWorkspace,
    household_id: UUID,
    session_id: UUID,
    *,
    user_id: UUID,
    error_code: str | None,
    actor: str,
    diagnostics: LinkDiagnostics | None = None,
) -> None:
    """The person closed Link. `error_code` is Plaid's short code only, never its message."""
    async with ws.tx(household_id) as tx:
        row = await tx.linking.get(session_id, lock=True)
        if row is None or row.user_id != user_id:
            raise NotFoundError("no such link session")
        if diagnostics is not None:
            await tx.linking.diagnose(session_id, diagnostics)
        if await tx.linking.finish(session_id, "exited", ws.clock.now(), error_code=error_code):
            await _audit(tx, actor, "link.exit", session_id, error=error_code or "none")


async def record_events(
    ws: LinkWorkspace,
    household_id: UUID,
    session_id: UUID,
    *,
    user_id: UUID,
    provider_session_id: str | None,
    events: Sequence[LinkEvent],
) -> int:
    """Steps inside the provider's screens, reported as they happen: an attempt that never
    finishes (the app closed, the bank kept asking) still shows how far it got. Not audited:
    diagnostics only, they change nothing about the session."""
    async with ws.tx(household_id) as tx:
        row = await tx.linking.get(session_id, lock=True)
        if row is None or row.user_id != user_id:
            raise NotFoundError("no such link session")
        if provider_session_id is not None:
            await tx.linking.diagnose(
                session_id, LinkDiagnostics(provider_session_id=provider_session_id)
            )
        return len(events) if await tx.linking.add_events(session_id, events) else 0


# ================================================================== worker side


async def _client_user_id(tx: LinkTx, row: LinkSessionRow) -> str:
    """Stable per person and household, meaningless to the provider (spec §3.2)."""
    cipher = await tx.keys.cipher(KeyPurpose.PAYLOAD)
    who = row.person_id or row.user_id
    return cipher.hash(f"link-user|{row.adapter}|{who}".encode()).removeprefix("hmac:")[:40]


async def issue_token(
    ws: LinkWorkspace,
    linker: Linker,
    credentials: CredentialStoreLike,
    household_id: UUID,
    session_id: UUID,
) -> str:
    async with ws.tx(household_id) as tx:
        row = await tx.linking.get(session_id)
        if row is None or row.status != "pending":
            return "skipped"
        client_user_id = await _client_user_id(tx, row)
    access: SecretValue | None = None
    if row.mode == "update" and row.connection_id is not None:
        access = await credentials.read(household_id, row.connection_id)
        if access is None:
            return await _fail(ws, household_id, session_id, "no_credential")
    try:
        issued = await linker.link_token(client_user_id, access)
    except ProviderLinkError as exc:
        return await _fail(
            ws, household_id, session_id, "item_limit" if exc.item_limit else exc.code
        )
    async with ws.tx(household_id) as tx:
        expires = min(issued.expires_at, row.expires_at)
        await tx.linking.ready(session_id, issued.token, expires)
    return "ready"


async def fail_unconfigured(ws: LinkWorkspace, household_id: UUID, session_id: UUID) -> str:
    return await _fail(ws, household_id, session_id, "provider_unavailable")


async def _fail(ws: LinkWorkspace, household_id: UUID, session_id: UUID, code: str) -> str:
    async with ws.tx(household_id) as tx:
        await tx.linking.finish(session_id, "failed", ws.clock.now(), error_code=code[:64])
    return f"failed:{code}"


async def finish_link(
    ws: LinkWorkspace,
    linker: Linker,
    credentials: CredentialStoreLike,
    opener: IntakeOpener,
    household_id: UUID,
    session_id: UUID,
) -> str:
    now = ws.clock.now()
    async with ws.tx(household_id) as tx:
        row = await tx.linking.get(session_id, lock=True)
        if row is None or row.status != "exchanging" or row.public_token_sealed is None:
            return "skipped"
        if row.expires_at <= now:
            await tx.linking.finish(session_id, "expired", now)
            return "expired"
        if row.mode == "update" and row.connection_id is not None:
            # Update mode: same Item, same access token. Nothing to exchange.
            await tx.linking.mark_reauthed(row.connection_id, now)
            await tx.linking.finish(session_id, "done", now, connection_id=row.connection_id)
            await tx.jobs.sync(household_id, row.connection_id, "repair")
            return "relinked"
        if row.institution_ext_id:
            existing = await tx.linking.live_item(
                row.adapter, row.person_id, row.institution_ext_id
            )
            if existing is not None:
                # Never exchange: an exchanged token is a new Item, and the free plan never
                # gives an Item back. The app offers Repair on the existing connection.
                await tx.linking.finish(session_id, "duplicate", now, connection_id=existing)
                return "duplicate"
        sealed = row.public_token_sealed
    version, body = sealed[0], sealed[1:]
    del version  # one intake key version so far (M1.2 §3.2)
    public = SecretValue(opener.open(body, session_aad(household_id, session_id)).decode())
    try:
        item = await linker.exchange(public)
    except ProviderLinkError as exc:
        return await _fail(
            ws, household_id, session_id, "item_limit" if exc.item_limit else exc.code
        )
    connection_id, consent_id = ws.ids.new(), ws.ids.new()
    async with ws.tx(household_id) as tx:
        cipher = await tx.keys.cipher(KeyPurpose.PAYLOAD)
        institution = await tx.linking.institution_for(
            row.adapter, row.institution_ext_id, row.institution_name
        )
        meta: dict[str, object] = {"environment": linker.environment}
        if row.institution_ext_id:
            meta["institution_ext_id"] = row.institution_ext_id
        await tx.linking.create_connection(
            NewProviderConnection(
                connection_id=connection_id,
                consent_id=consent_id,
                adapter=row.adapter,
                institution_id=institution,
                person_id=row.person_id,
                display_name=(row.institution_name or "Bank")[:200],
                item_ref=cipher.hash(f"item|{item.item_id}".encode()).removeprefix("hmac:"),
                meta=meta,
                consent_scope={
                    "provider": row.adapter,
                    "institution": row.institution_ext_id,
                    "read_only": True,
                },
                at=now,
            )
        )
        await tx.linking.count_item(row.adapter, linker.environment, now)
    # dg_cred: its own session, after the connection row exists. The first sync is queued only
    # once the token is stored, so it never runs without one.
    try:
        await credentials.write(household_id, connection_id, item.access_token)
    except Exception:
        # Without its token the Item is unreachable: give it back to Plaid rather than leave
        # it billed and orphaned (it still counts against the free plan).
        with contextlib.suppress(ProviderLinkError):
            await linker.remove(item.access_token)
        await _fail(ws, household_id, session_id, "credential_store")
        raise
    async with ws.tx(household_id) as tx:
        await tx.linking.finish(session_id, "done", ws.clock.now(), connection_id=connection_id)
        await tx.jobs.sync(household_id, connection_id, "link")
        await _audit(tx, f"user:{row.user_id}", "connection.create", connection_id, adapter="plaid")
    return "linked"


async def remove_at_provider(
    linker: Linker | None,
    credentials: CredentialStoreLike,
    household_id: UUID,
    connection_id: UUID,
    adapter: str,
) -> str:
    """Disconnect: tell the provider to drop the Item, then forget our copy of the token.

    A provider refusal other than "already gone" raises, so the job retries; the token is kept
    until the provider confirms, so a retry can still reach it.
    """
    token = await credentials.read(household_id, connection_id)
    if token is not None and linker is not None and adapter == linker.adapter:
        try:
            await linker.remove(token)
        except ProviderLinkError as exc:
            if exc.code != "gone":
                raise
    removed = await credentials.forget(household_id, connection_id)
    return "deleted" if removed else "already gone"


async def quota(
    ws: LinkWorkspace, household_id: UUID, adapter: str, environment: str
) -> Quota | None:
    async with ws.tx(household_id) as tx:
        return await tx.linking.quota(adapter, environment)


def warn_level(quota: Quota | None) -> str | None:
    """`None`, `near` (from 8 of 10) or `at_cap`: how strongly the app warns before Link."""
    if quota is None or quota.item_cap == 0:
        return None
    if quota.items_created >= quota.item_cap:
        return "at_cap"
    return "near" if quota.items_created >= min(WARN_FROM, quota.item_cap) else None


__all__ = [
    "LinkUnavailableError",
    "Started",
    "complete",
    "exit_session",
    "finish_link",
    "issue_token",
    "quota",
    "record_events",
    "remove_at_provider",
    "session",
    "start",
    "warn_level",
]
