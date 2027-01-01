"""Sync one connection, and re-project its raw records (docs/specs/M1.1.md §3.4-§3.6).

`run_sync` is the body of the `connectivity:sync_connection` job:

1. Open a `sync_run` (or skip: not due, disabled, consent withdrawn, no adapter).
2. Read the credential (dg_cred, outside any household transaction).
3. For each page, in ONE transaction: link the accounts it reports, store its raw items
   encrypted (`ON CONFLICT DO NOTHING`, so a re-sent page stores nothing new: INV-04), project
   the new items through the ledger, and advance the cursor. A crash resumes after the last
   committed page (NFR-034).
4. Close the run in a last transaction: data-quality checks on the touched accounts, the new
   connection status and next sync time, and the outbox events.

Connectivity never writes ledger tables itself: it calls `ledger.application` (ADR-005).
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID, uuid5

from dollarguru.contexts.connectivity.application.ports import (
    ConnectionRow,
    CredentialReader,
    LinkRow,
    RawRow,
    Tx,
    Workspace,
)
from dollarguru.contexts.connectivity.domain.adapter import (
    RAW_KINDS,
    AccountSeen,
    AdapterError,
    BalanceFact,
    Capability,
    FetchContext,
    RawItem,
    SourceAdapter,
    TxnFact,
    TxnRemoval,
)
from dollarguru.contexts.ledger.application import accounts as ledger_accounts
from dollarguru.contexts.ledger.application.events import TRANSACTIONS_CHANGED, changed_payload
from dollarguru.contexts.ledger.application.projection import (
    ApplyReport,
    BalanceInput,
    TxnInput,
    apply,
)
from dollarguru.contexts.platform.application.keys import KeyPurpose, row_aad
from dollarguru.core.hashing import canonical_json
from dollarguru.core.provenance import DataSource
from dollarguru.engines import account_match
from dollarguru.engines.connection_health import (
    ConnStatus,
    ErrorCode,
    Outcome,
    RunResult,
    after_run,
    next_sync_at,
)

log = logging.getLogger(__name__)

# Stable ids (§3.5): the same household, connection and external id always give the same row,
# so annotations, splits and transfer links survive re-projection and repair.
TXN_NS = UUID("6f1c3a52-6d55-4b8e-9a0e-2f4b1c7d9e01")
ACCOUNT_NS = UUID("0d6b8a3e-1f7c-4c2a-8e55-7a9b3c2d1e04")
# `link`: the first sync of a new Plaid Item; `followup`: the syncs a minute or two after a
# manual Plaid refresh, which pick up what Plaid fetched without webhooks (M1.3 §3.4, Q4).
TRIGGERS = frozenset(
    {"scheduled", "manual", "app_open", "repair", "webhook", "import", "link", "followup"}
)
# A secondary route takes over a joint account when every primary route has had no successful
# sync for this long (the same 72 h after which a balance is stale, NFR-036).
PROMOTE_AFTER = timedelta(hours=72)
REPROJECT_BATCH = 500

# The data_source recorded on facts from each adapter. The fixture replays Plaid-shaped data and
# is registered only when DG_ENV is dev or test.
SOURCE_BY_ADAPTER: Mapping[str, DataSource] = {
    "plaid": DataSource.PLAID,
    "flinks": DataSource.FLINKS,
    "snaptrade": DataSource.SNAPTRADE,
    "questrade": DataSource.QUESTRADE_API,
    "wealthsimple": DataSource.WEALTHSIMPLE,
    "financekit": DataSource.FINANCEKIT,
    "file": DataSource.FILE_IMPORT,
    "email": DataSource.EMAIL,
    "wallet": DataSource.WALLET_TAP,
    "fixture": DataSource.PLAID,
}


def txn_id(household_id: UUID, connection_id: UUID, external_id: str) -> UUID:
    return uuid5(TXN_NS, f"{household_id}|{connection_id}|txn|{external_id}")


def account_id_for(household_id: UUID, connection_id: UUID, external_account_id: str) -> UUID:
    return uuid5(ACCOUNT_NS, f"{household_id}|{connection_id}|{external_account_id}")


def raw_aad(household_id: UUID, connection_id: UUID, kind: str, external_id: str) -> bytes:
    return row_aad("raw_record", household_id, connection_id, kind, external_id)


@dataclass(slots=True)
class SyncOutcome:
    run_id: UUID | None
    outcome: str  # success | partial | failed | skipped
    reason: str | None = None
    counts: dict[str, int] = field(default_factory=dict[str, int])
    status: ConnStatus | None = None


@dataclass(slots=True)
class _Progress:
    counts: Counter[str] = field(default_factory=Counter[str])
    report: ApplyReport = field(default_factory=ApplyReport)
    mismatches: Counter[UUID] = field(default_factory=Counter[UUID])
    closed: set[UUID] = field(default_factory=set[UUID])
    results: dict[str, str] = field(default_factory=dict[str, str])  # optional calls (codes)
    # Accounts whose type the provider reported: its code when it is not in our table, else None.
    types: dict[UUID, str | None] = field(default_factory=dict[UUID, str | None])

    @property
    def guessed(self) -> set[UUID]:
        return {a for a, code in self.types.items() if code is not None}

    def totals(self) -> dict[str, int]:
        out = dict(self.counts)
        out.update({k: v for k, v in self.report.counts().items() if v})
        return dict(sorted(out.items()))


# ------------------------------------------------------------------------------------ run_sync


async def run_sync(
    ws: Workspace,
    credentials: CredentialReader,
    household_id: UUID,
    connection_id: UUID,
    trigger: str,
) -> SyncOutcome:
    if trigger not in TRIGGERS:
        raise ValueError(f"unknown sync trigger {trigger!r}")
    started = ws.clock.now()
    run_id = ws.ids.new()
    async with ws.tx(household_id) as tx:
        conn = await tx.store.connection(connection_id, lock=True)
        if conn is None:
            return SyncOutcome(None, "skipped", "not_found")
        if trigger == "scheduled" and conn.next_sync_at is not None and conn.next_sync_at > started:
            # A second scheduler tick or a catch-up run: the connection is not due yet.
            return SyncOutcome(None, "skipped", "not_due")
        adapter = ws.adapter(conn.adapter)
        skip = _skip_reason(conn, adapter)
        if skip is not None or adapter is None:
            await _record_skip(tx, ws, conn, run_id, trigger, skip or "no_adapter", started)
            return SyncOutcome(run_id, "skipped", skip or "no_adapter")
        await tx.store.start_run(
            run_id, connection_id, trigger, conn.cursor, adapter.version, started
        )

    credential = await credentials.read(household_id, connection_id)
    ctx = FetchContext(household_id, connection_id, credential, started, trigger)
    progress = _Progress()
    cursor = conn.cursor
    pages = 0
    error: ErrorCode | None = None
    detail: str | None = None
    notes: list[str] = []
    try:
        async for page in adapter.fetch(ctx, cursor):
            async with ws.tx(household_id) as tx:
                links = await _link_accounts(tx, ws, conn, page.accounts, progress)
                fresh = await _store_raw(tx, ws, conn, run_id, page.items, progress)
                await _project(tx, ws, conn, adapter, links, fresh, progress)
                await tx.store.set_cursor(connection_id, page.cursor)
            cursor = page.cursor
            pages += 1
            progress.results.update(page.results)
            if page.note:
                notes.append(page.note)
    except AdapterError as exc:
        error, detail = exc.code, exc.detail or None
    except Exception as exc:
        # Only the exception type is logged: messages can quote provider payloads.
        log.error("sync of connection %s failed: %s", connection_id, type(exc).__name__)
        error, detail = ErrorCode.INTERNAL, type(exc).__name__

    outcome = Outcome.SUCCESS if error is None else Outcome.PARTIAL if pages else Outcome.FAILED
    progress.counts["pages"] = pages
    # A successful run can have notes too: an optional product that failed (M1.3 §16).
    detail = "; ".join([*notes, *([detail] if detail else [])]) or None
    end = _RunEnd(run_id, outcome, error, detail, cursor, trigger)
    return await _finish(ws, conn, adapter, end, progress)


def _skip_reason(conn: ConnectionRow, adapter: SourceAdapter | None) -> str | None:
    if conn.status is ConnStatus.DISABLED:
        return "disabled"
    if conn.consent_revoked:
        return "consent_revoked"
    if adapter is None:
        return "no_adapter"
    return None


async def _record_skip(
    tx: Tx,
    ws: Workspace,
    conn: ConnectionRow,
    run_id: UUID,
    trigger: str,
    reason: str,
    at: datetime,
) -> None:
    error = {"consent_revoked": ErrorCode.CONSENT_REVOKED, "no_adapter": ErrorCode.INTERNAL}.get(
        reason
    )
    await tx.store.start_run(run_id, conn.connection_id, trigger, conn.cursor, "none", at)
    await tx.store.finish_run(
        run_id,
        outcome="skipped",
        counts={},
        cursor_after=conn.cursor,
        error_code=error.value if error else None,
        error_detail=reason,
        at=at,
    )
    if reason == "consent_revoked":
        state = after_run(conn.health, RunResult(Outcome.FAILED, error, at), conn.last_success_at)
        await tx.store.save_health(
            conn.connection_id,
            state,
            last_success_at=conn.last_success_at,
            last_error_code=ErrorCode.CONSENT_REVOKED.value,
            next_sync_at=None,
        )
        await _status_event(tx, conn, state.status)
    elif reason == "no_adapter":
        # Nothing will change until a deploy registers the adapter: wait a normal interval.
        await tx.store.set_next_sync(
            conn.connection_id,
            next_sync_at(conn.connection_id, conn.health, RunResult(Outcome.SUCCESS, None, at)),
        )


async def _candidates(
    tx: Tx,
) -> tuple[list[account_match.LedgerAccount], dict[UUID, tuple[set[str], set[str], set[str]]]]:
    """Every ledger account as a linking candidate, with the masks and adapters of its links."""
    ledger_rows = await tx.ledger.accounts_for_matching()
    link_info: dict[UUID, tuple[set[str], set[str], set[str]]] = {}
    for account, mask, adapter, shadowable in await tx.store.link_adapters():
        masks, adapters, live = link_info.setdefault(account, (set(), set(), set()))
        if mask:
            masks.add(mask)
        adapters.add(adapter)
        if shadowable:
            live.add(adapter)
    empty: tuple[set[str], set[str], set[str]] = (set(), set(), set())
    candidates = [
        account_match.LedgerAccount(
            account_id=a_id,
            institution_id=inst,
            currency=currency,
            kind=kind,
            masks=frozenset(link_info.get(a_id, empty)[0]),
            adapters=frozenset(link_info.get(a_id, empty)[1]),
            closed=closed,
            live_adapters=frozenset(link_info.get(a_id, empty)[2]),
        )
        for a_id, inst, currency, kind, closed in ledger_rows
    ]
    return candidates, link_info


async def _link_accounts(
    tx: Tx,
    ws: Workspace,
    conn: ConnectionRow,
    seen: Sequence[AccountSeen],
    progress: _Progress,
) -> dict[str, LinkRow]:
    links = await _linked(tx, ws, conn, seen, progress)
    for s in seen:
        if s.type_known is None:
            continue
        account = links[s.external_account_id].account_id
        progress.types[account] = None if s.type_known else s.subtype or ""
    return links


async def _linked(
    tx: Tx,
    ws: Workspace,
    conn: ConnectionRow,
    seen: Sequence[AccountSeen],
    progress: _Progress,
) -> dict[str, LinkRow]:
    links = {link.external_account_id: link for link in await tx.store.links(conn.connection_id)}
    pending = [s for s in seen if s.external_account_id not in links]
    for s in seen:
        if s.closed and s.external_account_id in links:
            progress.closed.add(links[s.external_account_id].account_id)
        if s.external_account_id in links:
            await tx.store.touch_link(
                conn.connection_id,
                s.external_account_id,
                mask=s.mask,
                name=s.name,
                history_from=s.history_from,
            )
    if not pending:
        return links
    candidates, link_info = await _candidates(tx)
    for s in pending:
        kind = s.kind if s.kind in ledger_accounts.ACCOUNT_KINDS else "other_asset"
        found = account_match.match(
            account_match.SeenAccount(conn.institution_id, s.currency, kind, s.mask),
            conn.adapter,
            candidates,
        )
        role = "primary"
        if found.link_to is not None:
            target = found.link_to
            role = "secondary" if found.secondary else "primary"
            progress.counts["accounts_secondary" if found.secondary else "accounts_linked"] += 1
        else:
            target = account_id_for(conn.household_id, conn.connection_id, s.external_account_id)
            await ledger_accounts.create_linked_account(
                tx.ledger,
                ledger_accounts.NewAccount(
                    account_id=target,
                    name=ledger_accounts.clean_name(s.name),
                    kind=kind,
                    subtype=s.subtype,
                    currency=s.currency,
                    jurisdiction=conn.institution_country or "CA",
                    institution_id=conn.institution_id,
                    owner_person_id=conn.person_id,
                    registered_plan=s.registered_plan,
                ),
            )
            progress.counts["accounts_created"] += 1
            for candidate in found.suggest:
                if await tx.store.add_suggestion(
                    ws.ids.new(), conn.connection_id, s.external_account_id, target, candidate
                ):
                    progress.counts["link_suggestions"] += 1
        await tx.store.add_link(
            conn.connection_id,
            s.external_account_id,
            target,
            mask=s.mask,
            name=s.name,
            history_from=s.history_from,
            role=role,
        )
        if s.closed:
            progress.closed.add(target)
        link_info.setdefault(target, (set(), set(), set()))[1].add(conn.adapter)
        links[s.external_account_id] = LinkRow(
            conn.connection_id,
            s.external_account_id,
            target,
            s.mask,
            False,
            s.history_from,
            None,
            role,
        )
    return links


async def _store_raw(
    tx: Tx,
    ws: Workspace,
    conn: ConnectionRow,
    run_id: UUID | None,
    items: Iterable[RawItem],
    progress: _Progress,
) -> list[tuple[UUID, RawItem]]:
    cipher = await tx.keys.cipher(KeyPurpose.PAYLOAD)
    fresh: list[tuple[UUID, RawItem]] = []
    for item in items:
        if item.kind not in RAW_KINDS:
            raise AdapterError(ErrorCode.BAD_DATA, f"unknown raw kind {item.kind!r}")
        body = canonical_json(dict(item.payload))
        # The hash covers the payload only, so re-fetching the same record later (a new
        # observed_at) is still a duplicate. The sealed envelope keeps observed_at for
        # re-projection.
        digest = cipher.hash(body.encode())
        envelope = canonical_json({"observed_at": item.observed_at.isoformat(), "payload": body})
        raw_id = ws.ids.new()
        sealed = cipher.seal(
            envelope.encode(),
            raw_aad(conn.household_id, conn.connection_id, item.kind, item.external_id),
        )
        if await tx.store.insert_raw(
            raw_id,
            conn.connection_id,
            run_id,
            item.kind,
            item.external_id,
            sealed,
            digest,
            cipher.version,
            import_batch_id=item.batch_id,
        ):
            progress.counts["raw_new"] += 1
            fresh.append((raw_id, item))
        else:
            progress.counts["raw_duplicate"] += 1
    return fresh


async def _project(
    tx: Tx,
    ws: Workspace,
    conn: ConnectionRow,
    adapter: SourceAdapter,
    links: Mapping[str, LinkRow],
    raws: Sequence[tuple[UUID, RawItem]],
    progress: _Progress,
) -> None:
    if not raws:
        return
    currencies = {a_id: cur for a_id, _, cur, _, _ in await tx.ledger.accounts_for_matching()}
    source = SOURCE_BY_ADAPTER[conn.adapter]
    txns: list[TxnInput] = []
    balances: list[BalanceInput] = []
    removals: list[tuple[UUID, UUID, datetime]] = []
    for raw_id, item in raws:
        for fact in adapter.project(item):
            link = links.get(fact.external_account_id)
            if link is None or link.unlinked_at is not None:
                progress.counts["facts_unlinked"] += 1
                continue
            if link.role == "secondary":
                # Another live route already books this account (joint account, §3.6).
                progress.counts["facts_secondary"] += 1
                continue
            if isinstance(fact, TxnRemoval):
                removed = txn_id(conn.household_id, conn.connection_id, fact.external_id)
                removals.append((removed, link.account_id, item.observed_at))
            elif isinstance(fact, TxnFact):
                txn = _txn_input(conn, link, raw_id, item, fact, source, currencies, progress)
                if txn is not None:
                    txns.append(txn)
            else:
                balances.append(_balance_input(conn, link, fact, source, currencies, progress))
    filtered = [b for b in balances if b.current.currency.code == currencies[b.account_id]]
    await apply(tx.ledger, ws.ids, txns, filtered, progress.report, removals=removals)


def _txn_input(
    conn: ConnectionRow,
    link: LinkRow,
    raw_id: UUID,
    item: RawItem,
    fact: TxnFact,
    source: DataSource,
    currencies: Mapping[UUID, str],
    progress: _Progress,
) -> TxnInput | None:
    if fact.amount.currency.code != currencies[link.account_id]:
        # FR-325 "wrong currency": never book a foreign amount as if it were the account's.
        progress.mismatches[link.account_id] += 1
        progress.counts["facts_currency_mismatch"] += 1
        return None
    amount = -fact.amount if link.invert_amounts else fact.amount
    original = fact.original_amount
    if original is not None and link.invert_amounts:
        original = -original
    return TxnInput(
        txn_id=txn_id(conn.household_id, conn.connection_id, fact.external_id),
        account_id=link.account_id,
        connection_id=conn.connection_id,
        raw_record_id=raw_id,
        external_id=fact.external_id,
        identity=f"{conn.connection_id}|{fact.external_id}",
        source=source,
        certainty=fact.certainty,
        amount=amount,
        description=fact.description,
        posted_on=fact.posted_on,
        authorized_at=fact.authorized_at,
        observed_at=item.observed_at,
        pending_ref=fact.pending_ref,
        original_amount=original,
        fx_rate=fact.fx_rate,
        kind=fact.kind,
        bank_description=fact.bank_description,
        provider_merchant=fact.provider_merchant,
        provider_category=fact.provider_category,
        provider_confidence=fact.provider_confidence,
    )


def _balance_input(
    conn: ConnectionRow,
    link: LinkRow,
    fact: BalanceFact,
    source: DataSource,
    currencies: Mapping[UUID, str],
    progress: _Progress,
) -> BalanceInput:
    if fact.current.currency.code != currencies[link.account_id]:
        progress.mismatches[link.account_id] += 1
        progress.counts["facts_currency_mismatch"] += 1
    return BalanceInput(
        account_id=link.account_id,
        as_of=fact.as_of,
        current=fact.current,
        available=fact.available,
        limit=fact.limit,
        source=source,
        source_ref=fact.source_ref or f"{conn.connection_id}|{fact.external_account_id}",
        certainty=fact.certainty,
    )


@dataclass(frozen=True, slots=True)
class _RunEnd:
    run_id: UUID
    outcome: Outcome
    error: ErrorCode | None
    detail: str | None
    cursor: str | None
    trigger: str = "scheduled"


# Adapters whose manual sync asks the provider to refresh, and the follow-up syncs that pick up
# what it fetched (no webhooks, M1.3 Q4).
REFRESH_FOLLOWUPS: Mapping[str, tuple[timedelta, ...]] = {
    "plaid": (timedelta(minutes=2), timedelta(minutes=10)),
}
# After a new Item's first sync: Plaid gathers up to two years of history in the background
# (minutes, sometimes longer) and no webhook tells us when it is done.
LINK_FOLLOWUPS: Mapping[str, tuple[timedelta, ...]] = {
    "plaid": (timedelta(minutes=5), timedelta(minutes=30), timedelta(hours=2)),
}
_FOLLOWUPS = {"manual": REFRESH_FOLLOWUPS, "link": LINK_FOLLOWUPS}


async def _finish(
    ws: Workspace,
    conn: ConnectionRow,
    adapter: SourceAdapter,
    end: _RunEnd,
    progress: _Progress,
) -> SyncOutcome:
    run_id, outcome, error, detail, cursor = (
        end.run_id,
        end.outcome,
        end.error,
        end.detail,
        end.cursor,
    )
    async with ws.tx(conn.household_id) as tx:
        finished = ws.clock.now()
        current = await tx.store.connection(conn.connection_id, lock=True)
        if current is None:  # deleted while syncing (household deletion): nothing to record
            return SyncOutcome(run_id, outcome.value, "not_found")
        if outcome is Outcome.SUCCESS:
            await _promote_secondaries(tx, conn, finished, progress)
        touched = sorted(progress.report.accounts | progress.guessed)
        quality = await _quality(tx, ws, adapter, touched, progress, finished)
        progress.counts["findings_open"] = quality
        run = RunResult(outcome, error, finished)
        state = after_run(current.health, run, current.last_success_at)
        last_success = finished if outcome is Outcome.SUCCESS else current.last_success_at
        await tx.store.finish_run(
            run_id,
            outcome=outcome.value,
            counts=progress.totals(),
            cursor_after=cursor,
            error_code=error.value if error else None,
            error_detail=detail,
            at=finished,
            results=progress.results,
        )
        await tx.store.save_health(
            conn.connection_id,
            state,
            last_success_at=last_success,
            last_error_code=error.value if error else None,
            # Statement-import routes have no schedule: the next commit starts their sync.
            next_sync_at=None
            if conn.adapter == "file"
            else next_sync_at(conn.connection_id, state, run),
        )
        await tx.store.emit(
            "connectivity.sync_completed",
            conn.connection_id,
            {
                "connection_id": str(conn.connection_id),
                "run_id": str(run_id),
                "outcome": outcome.value,
            },
        )
        if state.status is not current.status:
            await _status_event(tx, current, state.status)
        await _changed_event(tx, progress.report)
        if end.trigger in _FOLLOWUPS and outcome is not Outcome.FAILED:
            for delay in _FOLLOWUPS[end.trigger].get(conn.adapter, ()):
                await tx.jobs.followup(conn.household_id, conn.connection_id, finished + delay)
    return SyncOutcome(
        run_id, outcome.value, error.value if error else None, progress.totals(), state.status
    )


async def _promote_secondaries(
    tx: Tx, conn: ConnectionRow, at: datetime, progress: _Progress
) -> None:
    """A secondary route takes over an account whose primary routes stopped working (§3.6).

    Runs after a successful sync of the secondary's own connection. The account is re-projected
    from this connection's stored records; the old primary becomes secondary, so the two routes
    never both count.
    """
    mine = [link for link in await tx.store.links(conn.connection_id) if link.role == "secondary"]
    if not mine:
        return
    by_id = {c.connection_id: c for c in await tx.store.connections()}
    others = [link for link in await tx.store.links() if link.connection_id != conn.connection_id]
    promoted = False
    since: datetime | None = None
    for link in mine:
        if link.unlinked_at is not None:
            continue
        primaries = [
            by_id[o.connection_id]
            for o in others
            if o.account_id == link.account_id
            and o.unlinked_at is None
            and o.role == "primary"
            and o.connection_id in by_id
        ]
        working = [
            c
            for c in primaries
            if c.status is not ConnStatus.DISABLED
            and c.last_success_at is not None
            and at - c.last_success_at < PROMOTE_AFTER
        ]
        if working:
            continue
        # Project only what this route stored after the old primary's last good sync, so the
        # history the old route already booked is not booked twice.
        last = max((c.last_success_at for c in primaries if c.last_success_at), default=None)
        since = last if since is None or last is None else min(since, last)
        await tx.store.demote_others(link.account_id, conn.connection_id)
        await tx.store.set_role(conn.connection_id, link.external_account_id, "primary")
        progress.counts["links_promoted"] += 1
        promoted = True
    if promoted:
        await tx.jobs.reproject(conn.household_id, conn.connection_id, since=since)


async def _quality(
    tx: Tx,
    ws: Workspace,
    adapter: SourceAdapter,
    touched: Sequence[UUID],
    progress: _Progress,
    at: datetime,
) -> int:
    if not touched:
        return 0
    capable = frozenset(touched) if Capability.BALANCES in adapter.capabilities else frozenset()
    report = await ledger_accounts.check_quality(
        tx.ledger,
        ws.ids,
        touched,
        as_of=at,
        mismatches=dict(progress.mismatches),
        closed=frozenset(progress.closed),
        balances_capable=capable,
        types=dict(progress.types),
    )
    return report.open


async def _status_event(tx: Tx, conn: ConnectionRow, status: ConnStatus) -> None:
    await tx.store.emit(
        "connectivity.connection_status_changed",
        conn.connection_id,
        {"connection_id": str(conn.connection_id), "from": conn.status.value, "to": status.value},
    )


async def _changed_event(tx: Tx, report: ApplyReport) -> None:
    changed = (
        report.txns_new
        + report.txns_updated
        + report.superseded
        + report.txns_removed
        + report.txns_enriched
    )
    if not changed or not report.accounts:
        return
    payload = changed_payload(report.accounts, report.first_day, report.last_day)
    await tx.store.emit(TRANSACTIONS_CHANGED, min(report.accounts), payload)


# ------------------------------------------------------------------------------------ reproject


@dataclass(slots=True)
class ReprojectOutcome:
    raw_records: int = 0
    counts: dict[str, int] = field(default_factory=dict[str, int])


async def reproject(
    ws: Workspace,
    household_id: UUID,
    connection_id: UUID,
    since: datetime | None = None,
) -> ReprojectOutcome:
    """Decrypt every raw record of the connection, oldest first, and re-apply its facts.

    Deterministic and idempotent: rows that come out the same are not written (INV-04).
    Run after a parser fix, an `invert_amounts` fix or an accepted link suggestion; with
    `since`, only records received from then on (a promoted secondary route, M1.3 §3.6).
    """
    out = ReprojectOutcome()
    progress = _Progress()
    after: tuple[datetime, UUID] | None = (since, UUID(int=0)) if since is not None else None
    adapter: SourceAdapter | None = None
    while True:
        async with ws.tx(household_id) as tx:
            conn = await tx.store.connection(connection_id)
            if conn is None:
                return out
            adapter = adapter or ws.adapter(conn.adapter)
            if adapter is None:
                raise LookupError(f"no adapter registered for {conn.adapter!r}")
            rows = await tx.store.raw_records(connection_id, after, REPROJECT_BATCH)
            if not rows:
                break
            links = {link.external_account_id: link for link in await tx.store.links(connection_id)}
            items: list[tuple[UUID, RawItem]] = []
            for r in rows:
                items.append((r.raw_id, await open_raw(tx, household_id, connection_id, r)))
            await _project(tx, ws, conn, adapter, links, items, progress)
            out.raw_records += len(rows)
            after = (rows[-1].received_at, rows[-1].raw_id)
    if adapter is not None and progress.report.accounts:
        async with ws.tx(household_id) as tx:
            await _quality(
                tx, ws, adapter, sorted(progress.report.accounts), progress, ws.clock.now()
            )
            await _changed_event(tx, progress.report)
    out.counts = progress.totals()
    return out


async def open_raw(tx: Tx, household_id: UUID, connection_id: UUID, r: RawRow) -> RawItem:
    plain = await tx.keys.open(
        KeyPurpose.PAYLOAD,
        r.key_version,
        r.payload_enc,
        raw_aad(household_id, connection_id, r.kind, r.external_id),
    )
    return _decode(r.kind, r.external_id, plain)


def _decode(kind: str, external_id: str, plain: bytes) -> RawItem:
    envelope = json.loads(plain)
    return RawItem(
        kind=kind,
        external_id=external_id,
        payload=json.loads(envelope["payload"]),
        observed_at=datetime.fromisoformat(envelope["observed_at"]),
    )


__all__ = [
    "ACCOUNT_NS",
    "TXN_NS",
    "ReprojectOutcome",
    "SyncOutcome",
    "account_id_for",
    "open_raw",
    "reproject",
    "run_sync",
    "txn_id",
]
