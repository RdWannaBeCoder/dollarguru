"""The Health Center and the user's connection actions (docs/specs/M1.1.md §3.7-§3.11, §4).

Read models for `/v1/accounts` and `/v1/connections`, and the writes behind refresh, repair,
disconnect, link suggestions, duplicate review and finding fixes. Every write is audited on the
household chain in the same transaction, and any follow-up work (a sync, a re-projection,
deleting a credential) is deferred in that transaction too, so it starts only if the write
commits.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from uuid import UUID

from dollarguru.contexts.connectivity.application.ports import (
    ConnectionRow,
    ConnectivityStore,
    NoticeRow,
    RunRow,
    SuggestionRow,
    Tx,
    Workspace,
)
from dollarguru.contexts.connectivity.domain.adapter import RepairAction, RepairKind, default_repair
from dollarguru.contexts.ledger.application import accounts as ledger
from dollarguru.contexts.ledger.application.events import (
    TRANSACTIONS_CHANGED,
    changed_payload,
    changed_rows,
)
from dollarguru.contexts.platform.application.audit import AuditEntry, record
from dollarguru.contexts.platform.application.fx import currency_registry, rate_on
from dollarguru.core.currency import Currency
from dollarguru.core.fx import FxRate
from dollarguru.core.money import Money
from dollarguru.engines import freshness
from dollarguru.engines.connection_health import (
    APP_OPEN_REFRESH_AFTER,
    DEFAULT_MIN_REFRESH,
    AccountStatus,
    ConnStatus,
    HealthState,
    account_status,
    refresh_allowed,
)

BASE_CURRENCY = "CAD"  # household base currency; per-household setting arrives with M1.8
RECENT_RUNS = 20


class ConnectivityError(Exception):
    """Base for errors the API maps to problem responses."""


class NotFoundError(ConnectivityError):
    pass


class ConflictError(ConnectivityError):
    pass


class InvalidInputError(ConnectivityError):
    pass


class NotYoursError(ConnectivityError):
    """Someone else's bank login: only they may repair or disconnect it (M1.12 §3.3)."""


class RefreshTooSoonError(ConnectivityError):
    def __init__(self, retry_after: timedelta) -> None:
        super().__init__("a refresh ran recently; try again later")
        self.retry_after = retry_after


# ------------------------------------------------------------------------------------ read models


@dataclass(frozen=True, slots=True)
class AccountView:
    account: ledger.AccountRow
    side: str
    status: AccountStatus
    stale: bool
    connection_ids: tuple[UUID, ...]


@dataclass(frozen=True, slots=True)
class AtRiskView:
    total: Money
    account_ids: tuple[UUID, ...]
    rates: tuple[FxRate, ...]
    engine_version: str
    inputs_hash: str


@dataclass(frozen=True, slots=True)
class ConnectionView:
    connection: ConnectionRow
    account_ids: tuple[UUID, ...]
    repair: RepairAction | None
    balance_at_risk: Money
    syncing: bool


@dataclass(frozen=True, slots=True)
class HealthCenter:
    connections: tuple[ConnectionView, ...]
    needs_attention: int
    at_risk: AtRiskView
    as_of: datetime


@dataclass(frozen=True, slots=True)
class AlternativeRoute:
    """Another way to bring this bank's data in today (FR-323)."""

    adapter: str
    action: str  # import_statement | connect_plaid
    label: str


@dataclass(frozen=True, slots=True)
class ConnectionDetail:
    view: ConnectionView
    runs: tuple[RunRow, ...]
    notices: tuple[NoticeRow, ...]
    suggestions: tuple[SuggestionRow, ...]
    alternatives: tuple[AlternativeRoute, ...] = ()


# Routes a person can start from the app today. Email alerts (ADR-022) join when built.
_ROUTE_ACTIONS = {
    "file": ("import_statement", "Import a statement"),
    "plaid": ("connect_plaid", "Connect through Plaid"),
}


def alternative_routes(
    current_adapter: str, routing: Sequence[str], status: ConnStatus
) -> tuple[AlternativeRoute, ...]:
    """The institution's other routes, statement import always among them (any bank issues
    statements). While a connection needs attention, the statement comes first: it works now,
    whatever the provider's trouble."""
    order = [r for r in routing if r in _ROUTE_ACTIONS]
    if "file" not in order:
        order.append("file")
    if _needs_attention(status) and "file" in order:
        order.remove("file")
        order.insert(0, "file")
    return tuple(AlternativeRoute(r, *_ROUTE_ACTIONS[r]) for r in order if r != current_adapter)


@dataclass(slots=True)
class _Snapshot:
    connections: list[ConnectionRow]
    accounts: list[ledger.AccountRow]
    links_by_account: dict[UUID, list[tuple[UUID, bool]]] = field(
        default_factory=dict[UUID, list[tuple[UUID, bool]]]
    )
    running: frozenset[UUID] = frozenset()


def _needs_attention(status: ConnStatus) -> bool:
    return status in {ConnStatus.DEGRADED, ConnStatus.NEEDS_REAUTH, ConnStatus.BROKEN}


async def _snapshot(tx: Tx) -> _Snapshot:
    snap = _Snapshot(await tx.store.connections(), await tx.ledger.accounts())
    for link in await tx.store.links():
        snap.links_by_account.setdefault(link.account_id, []).append(
            (link.connection_id, link.unlinked_at is not None)
        )
    snap.running = await tx.store.running()
    return snap


def _account_view(snap: _Snapshot, a: ledger.AccountRow, as_of: datetime) -> AccountView:
    by_id = {c.connection_id: c for c in snap.connections}
    links = snap.links_by_account.get(a.account_id, [])
    live = [cid for cid, unlinked in links if not unlinked]
    # An account on several routes takes its best route's status.
    statuses = [
        account_status(
            linked=True,
            unlinked=False,
            connection=by_id[cid].status if cid in by_id else None,
            running=cid in snap.running,
        )
        for cid in live
    ]
    if not links:
        status = AccountStatus.MANUAL
    elif not statuses:
        status = AccountStatus.DISCONNECTED
    else:
        order = [
            AccountStatus.SYNCING,
            AccountStatus.SYNCED,
            AccountStatus.NEEDS_ATTENTION,
            AccountStatus.DISCONNECTED,
        ]
        status = min(statuses, key=order.index)
    stale = bool(links) and freshness.is_stale(
        a.balance_as_of, as_of, file_only=_file_only(snap, live)
    )
    return AccountView(a, ledger.side(a.kind), status, stale, tuple(sorted(live, key=str)))


def _file_only(snap: _Snapshot, live: Sequence[UUID]) -> bool:
    """Every live route is a statement import: freshness uses the statement-cycle window."""
    adapters = {c.connection_id: c.adapter for c in snap.connections}
    return bool(live) and all(adapters.get(cid) == "file" for cid in live)


async def _rates(
    tx: Tx, accounts: Sequence[ledger.AccountRow], as_of: datetime
) -> dict[str, FxRate]:
    codes = sorted({a.balance.currency.code for a in accounts if a.balance} - {BASE_CURRENCY})
    if not codes:
        return {}
    registry = await currency_registry(tx.fx)
    return {c: (await rate_on(tx.fx, registry, c, BASE_CURRENCY, as_of.date())).rate for c in codes}


def _balances(snap: _Snapshot, only: set[UUID] | None = None) -> list[freshness.AccountBalance]:
    healthy = {c.connection_id for c in snap.connections if c.status is ConnStatus.HEALTHY}
    out: list[freshness.AccountBalance] = []
    for a in snap.accounts:
        if only is not None and a.account_id not in only:
            continue
        live = [
            cid for cid, unlinked in snap.links_by_account.get(a.account_id, []) if not unlinked
        ]
        out.append(
            freshness.AccountBalance(
                a.account_id,
                a.balance,
                a.balance_as_of,
                linked=bool(live),
                connection_healthy=any(cid in healthy for cid in live),
                file_only=_file_only(snap, live),
            )
        )
    return out


async def accounts_overview(ws: Workspace, household_id: UUID) -> list[AccountView]:
    as_of = ws.clock.now()
    async with ws.tx(household_id) as tx:
        snap = await _snapshot(tx)
    return [_account_view(snap, a, as_of) for a in snap.accounts]


async def account_detail(
    ws: Workspace, household_id: UUID, account_id: UUID
) -> tuple[AccountView, list[ledger.FindingRow], list[tuple[UUID, str, str | None]]]:
    """The account, its open findings and its routes (connection id, adapter, history_from)."""
    as_of = ws.clock.now()
    async with ws.tx(household_id) as tx:
        snap = await _snapshot(tx)
        found = [a for a in snap.accounts if a.account_id == account_id]
        if not found:
            raise NotFoundError("no such account")
        findings = await tx.ledger.open_findings([account_id])
        adapters = {c.connection_id: c.adapter for c in snap.connections}
        routes = [
            (
                link.connection_id,
                adapters.get(link.connection_id, "unknown"),
                link.history_from.isoformat() if link.history_from else None,
            )
            for link in await tx.store.links()
            if link.account_id == account_id and link.unlinked_at is None
        ]
    return _account_view(snap, found[0], as_of), findings, routes


async def health_center(ws: Workspace, household_id: UUID) -> HealthCenter:
    as_of = ws.clock.now()
    base = Currency(BASE_CURRENCY, 2)
    async with ws.tx(household_id) as tx:
        snap = await _snapshot(tx)
        rates = await _rates(tx, snap.accounts, as_of)
    risk = freshness.balance_at_risk(_balances(snap), base, rates, as_of)
    views: list[ConnectionView] = []
    for c in snap.connections:
        covered = {
            a_id
            for a_id, links in snap.links_by_account.items()
            for cid, unlinked in links
            if cid == c.connection_id and not unlinked
        }
        part = freshness.balance_at_risk(_balances(snap, covered), base, rates, as_of).value
        adapter = ws.adapter(c.adapter)
        repair = None
        if _needs_attention(c.status) or c.status is ConnStatus.DISABLED:
            repair = adapter.repair(c.error) if adapter else default_repair(c.error)
        views.append(
            ConnectionView(
                c,
                tuple(sorted(covered, key=str)),
                repair,
                part.total,
                c.connection_id in snap.running,
            )
        )
    return HealthCenter(
        tuple(views),
        sum(1 for c in snap.connections if _needs_attention(c.status)),
        AtRiskView(
            risk.value.total,
            risk.value.account_ids,
            risk.value.rates,
            risk.engine_version,
            risk.inputs_hash,
        ),
        as_of,
    )


async def connection_detail(
    ws: Workspace, household_id: UUID, connection_id: UUID
) -> ConnectionDetail:
    center = await health_center(ws, household_id)
    views = [v for v in center.connections if v.connection.connection_id == connection_id]
    if not views:
        raise NotFoundError("no such connection")
    view = views[0]
    async with ws.tx(household_id) as tx:
        runs = await tx.store.runs(connection_id, RECENT_RUNS)
        inst = view.connection.institution_id
        notices = await tx.store.notices([inst] if inst else [], ws.clock.now())
        suggestions = await tx.store.suggestions(connection_id)
        routing = await tx.store.institution_routing(inst) if inst else []
    alternatives = alternative_routes(view.connection.adapter, routing, view.connection.status)
    return ConnectionDetail(view, tuple(runs), tuple(notices), tuple(suggestions), alternatives)


async def transactions(
    ws: Workspace,
    household_id: UUID,
    account_id: UUID,
    *,
    before: tuple[date | None, UUID] | None,
    limit: int,
    include_superseded: bool,
) -> list[ledger.TxnRow]:
    async with ws.tx(household_id) as tx:
        if not await tx.ledger.accounts(account_id):
            raise NotFoundError("no such account")
        return await tx.ledger.transactions(account_id, before, limit, include_superseded)


async def patch_account(
    ws: Workspace, household_id: UUID, account_id: UUID, patch: ledger.AccountPatch, *, actor: str
) -> AccountView:
    """FR-002: nickname, type, subtype and registered plan are editable; `hidden` hides without
    deleting. A sync never changes them back."""
    now = ws.clock.now()
    async with ws.tx(household_id) as tx:
        try:
            before = await ledger.account(tx.ledger, account_id)
            after = await ledger.update_account(tx.ledger, account_id, patch, now)
        except ledger.NotFoundError as exc:
            raise NotFoundError(str(exc)) from None
        except ledger.InvalidInputError as exc:
            raise InvalidInputError(str(exc)) from None
        if (before.kind, before.registered_plan) != (after.kind, after.registered_plan):
            # What the account is decides how its transfers are filed (M1.4 §3.1).
            days = await tx.ledger.days_with_partners(account_id)
            if days is not None:
                payload = changed_payload([account_id], *days)
                await tx.store.emit(TRANSACTIONS_CHANGED, account_id, payload)
        await _audit(tx, actor, "account.update", "account", account_id)
    return await _one_account(ws, household_id, account_id)


async def _one_account(ws: Workspace, household_id: UUID, account_id: UUID) -> AccountView:
    views = await accounts_overview(ws, household_id)
    return next(v for v in views if v.account.account_id == account_id)


async def confirm_type(
    ws: Workspace, household_id: UUID, account_id: UUID, *, actor: str
) -> AccountView:
    """The guessed type of an account whose provider type we don't know is right (M1.4 §3.1)."""
    async with ws.tx(household_id) as tx:
        try:
            await ledger.confirm_type(tx.ledger, account_id, ws.clock.now())
        except ledger.NotFoundError as exc:
            raise NotFoundError(str(exc)) from None
        await _audit(tx, actor, "account.confirm_type", "account", account_id)
    return await _one_account(ws, household_id, account_id)


# ------------------------------------------------------------------------------------ actions


async def _connection(tx: Tx, connection_id: UUID) -> ConnectionRow:
    conn = await tx.store.connection(connection_id, lock=True)
    if conn is None:
        raise NotFoundError("no such connection")
    return conn


async def own_connection(store: ConnectivityStore, connection_id: UUID) -> ConnectionRow:
    """The connection, for its own person (or anyone, when its person can't sign in)."""
    conn = await store.connection(connection_id)
    if conn is None:
        raise NotFoundError("no such connection")
    if not await store.may_manage(connection_id):
        raise NotYoursError("only the person whose bank login this is can do that")
    return conn


async def _audit(tx: Tx, actor: str, action: str, kind: str, target: UUID, **meta: str) -> None:
    await record(tx.audit, AuditEntry(actor, action, kind, str(target), meta=meta))


@dataclass(frozen=True, slots=True)
class Queued:
    connection_id: UUID
    job_id: int | None  # None: a run was already queued


async def request_refresh(
    ws: Workspace, household_id: UUID, connection_id: UUID, *, actor: str, trigger: str = "manual"
) -> Queued:
    """FR-008 manual refresh, limited to one per adapter `min_refresh` (default 15 min)."""
    now = ws.clock.now()
    async with ws.tx(household_id) as tx:
        conn = await _connection(tx, connection_id)
        if conn.status is ConnStatus.DISABLED:
            raise ConflictError("this connection is disconnected")
        adapter = ws.adapter(conn.adapter)
        floor = adapter.min_refresh if adapter else DEFAULT_MIN_REFRESH
        wait = refresh_allowed(await tx.store.last_started(connection_id), now, floor)
        if wait is not None:
            raise RefreshTooSoonError(wait)
        job = await tx.jobs.sync(household_id, connection_id, trigger)
        await _audit(tx, actor, "connection.refresh", "connection", connection_id, trigger=trigger)
    return Queued(connection_id, job)


async def refresh_on_open(ws: Workspace, household_id: UUID, *, actor: str) -> list[Queued]:
    """App open: queue every connection whose last success is over an hour old (FR-003).

    Connections waiting for the user (needs re-auth, disconnected) and ones inside their
    refresh floor are left alone; this never answers 429.
    """
    now = ws.clock.now()
    queued: list[Queued] = []
    async with ws.tx(household_id) as tx:
        for conn in await tx.store.connections():
            if conn.status in {ConnStatus.DISABLED, ConnStatus.NEEDS_REAUTH}:
                continue
            if conn.last_success_at and now - conn.last_success_at < APP_OPEN_REFRESH_AFTER:
                continue
            adapter = ws.adapter(conn.adapter)
            if adapter is None:
                continue
            last = await tx.store.last_started(conn.connection_id)
            if refresh_allowed(last, now, adapter.min_refresh) is not None:
                continue
            job = await tx.jobs.sync(household_id, conn.connection_id, "app_open")
            queued.append(Queued(conn.connection_id, job))
        if queued:
            await _audit(
                tx,
                actor,
                "connection.refresh_all",
                "household",
                household_id,
                count=str(len(queued)),
            )
    return queued


async def repair(
    ws: Workspace, household_id: UUID, connection_id: UUID, *, actor: str
) -> tuple[RepairAction, Queued | None]:
    """FR-321: say what fixes the connection; a `retry` repair queues a run straight away.

    Repair never creates a new connection, so accounts, history and annotations stay.
    """
    async with ws.tx(household_id) as tx:
        conn = await own_connection(tx.store, connection_id)
        adapter = ws.adapter(conn.adapter)
        action = adapter.repair(conn.error) if adapter else default_repair(conn.error)
        queued = None
        if action.kind is RepairKind.RETRY and conn.status is not ConnStatus.DISABLED:
            queued = Queued(
                connection_id, await tx.jobs.sync(household_id, connection_id, "repair")
            )
        await _audit(
            tx, actor, "connection.repair", "connection", connection_id, repair=action.kind.value
        )
    return action, queued


async def disconnect(ws: Workspace, household_id: UUID, connection_id: UUID, *, actor: str) -> int:
    """Stop syncing: unlink accounts (history kept, NFR-035), disable, forget the credential."""
    now = ws.clock.now()
    async with ws.tx(household_id) as tx:
        conn = await own_connection(tx.store, connection_id)
        unlinked = await tx.store.unlink_all(connection_id, now)
        if conn.status is not ConnStatus.DISABLED:
            state = HealthState(ConnStatus.DISABLED, now, conn.first_failure_at, conn.failure_count)
            await tx.store.save_health(
                connection_id,
                state,
                last_success_at=conn.last_success_at,
                last_error_code=conn.last_error_code,
                next_sync_at=None,
            )
            await tx.store.emit(
                "connectivity.connection_status_changed",
                connection_id,
                {"connection_id": str(connection_id), "from": conn.status.value, "to": "disabled"},
            )
        await tx.jobs.forget_credential(household_id, connection_id)
        await _audit(
            tx, actor, "connection.disconnect", "connection", connection_id, unlinked=str(unlinked)
        )
    return unlinked


async def decide_suggestion(
    ws: Workspace, household_id: UUID, suggestion_id: UUID, *, accept: bool, actor: str
) -> SuggestionRow:
    """FR-323: accepting moves the route onto the existing account and re-projects it; the
    account created for it is hidden (kept, never deleted)."""
    now = ws.clock.now()
    async with ws.tx(household_id) as tx:
        s = await tx.store.suggestion(suggestion_id)
        if s is None:
            raise NotFoundError("no such link suggestion")
        if s.status != "pending":
            raise ConflictError("this suggestion was already decided")
        await own_connection(tx.store, s.connection_id)
        status = "accepted" if accept else "dismissed"
        await tx.store.decide_suggestion(suggestion_id, status, now)
        if accept:
            await tx.store.relink(s.connection_id, s.external_account_id, s.candidate_account_id)
            await tx.ledger.update_account(s.new_account_id, ledger.AccountPatch(hidden=True))
            await tx.jobs.reproject(household_id, s.connection_id)
        await _audit(tx, actor, f"link_suggestion.{status}", "link_suggestion", suggestion_id)
    return SuggestionRow(
        s.suggestion_id,
        s.connection_id,
        s.external_account_id,
        s.new_account_id,
        s.candidate_account_id,
        status,
    )


async def decide_duplicate(
    ws: Workspace, household_id: UUID, review_id: UUID, *, confirm: bool, actor: str
) -> ledger.ReviewRow:
    async with ws.tx(household_id) as tx:
        try:
            row = await ledger.decide_duplicate(
                tx.ledger, review_id, confirm=confirm, actor=actor, at=ws.clock.now()
            )
        except ledger.NotFoundError as exc:
            raise NotFoundError(str(exc)) from None
        except ledger.ConflictError as exc:
            raise ConflictError(str(exc)) from None
        # Either way a row starts or stops counting, so its category and transfers change too.
        payload = await changed_rows(tx.ledger, (row.txn_id, row.duplicate_of_txn_id))
        await tx.store.emit(TRANSACTIONS_CHANGED, row.txn_id, payload)
        await _audit(tx, actor, f"duplicate.{row.status}", "txn_duplicate_review", review_id)
    return row


async def resolve_finding(
    ws: Workspace, household_id: UUID, finding_id: UUID, *, fix: bool, actor: str
) -> ledger.FindingRow:
    """FR-325: `fix` applies the check's fix (inverted signs: flip and re-project)."""
    async with ws.tx(household_id) as tx:
        try:
            row = await ledger.resolve_finding(
                tx.ledger, finding_id, status="fixed" if fix else "dismissed", at=ws.clock.now()
            )
        except ledger.NotFoundError as exc:
            raise NotFoundError(str(exc)) from None
        except ledger.ConflictError as exc:
            raise ConflictError(str(exc)) from None
        if fix and row.check == "inverted_sign":
            for cid in await tx.store.set_invert(row.account_id, True):
                await tx.jobs.reproject(household_id, cid)
        await _audit(tx, actor, f"finding.{row.status}", "data_quality_finding", finding_id)
    return row
