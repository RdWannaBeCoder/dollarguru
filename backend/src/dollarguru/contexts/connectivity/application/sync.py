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
from datetime import datetime
from uuid import UUID, uuid5

from dollarguru.contexts.connectivity.application.ports import (
    ConnectionRow,
    CredentialReader,
    LinkRow,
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
)
from dollarguru.contexts.ledger.application import accounts as ledger_accounts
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
TRIGGERS = frozenset({"scheduled", "manual", "app_open", "repair", "webhook", "import"})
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
    ctx = FetchContext(household_id, connection_id, credential, started)
    progress = _Progress()
    cursor = conn.cursor
    pages = 0
    error: ErrorCode | None = None
    detail: str | None = None
    try:
        async for page in adapter.fetch(ctx, cursor):
            async with ws.tx(household_id) as tx:
                links = await _link_accounts(tx, ws, conn, page.accounts, progress)
                fresh = await _store_raw(tx, ws, conn, run_id, page.items, progress)
                await _project(tx, ws, conn, adapter, links, fresh, progress)
                await tx.store.set_cursor(connection_id, page.cursor)
            cursor = page.cursor
            pages += 1
    except AdapterError as exc:
        error, detail = exc.code, exc.detail or None
    except Exception as exc:
        # Only the exception type is logged: messages can quote provider payloads.
        log.error("sync of connection %s failed: %s", connection_id, type(exc).__name__)
        error, detail = ErrorCode.INTERNAL, type(exc).__name__

    outcome = Outcome.SUCCESS if error is None else Outcome.PARTIAL if pages else Outcome.FAILED
    progress.counts["pages"] = pages
    end = _RunEnd(run_id, outcome, error, detail, cursor)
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


async def _link_accounts(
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
    ledger_rows = await tx.ledger.accounts_for_matching()
    link_info: dict[UUID, tuple[set[str], set[str]]] = {}
    for account, mask, adapter in await tx.store.link_adapters():
        masks, adapters = link_info.setdefault(account, (set(), set()))
        if mask:
            masks.add(mask)
        adapters.add(adapter)
    candidates = [
        account_match.LedgerAccount(
            account_id=a_id,
            institution_id=inst,
            currency=currency,
            kind=kind,
            masks=frozenset(link_info.get(a_id, (set[str](), set[str]()))[0]),
            adapters=frozenset(link_info.get(a_id, (set[str](), set[str]()))[1]),
            closed=closed,
        )
        for a_id, inst, currency, kind, closed in ledger_rows
    ]
    for s in pending:
        kind = s.kind if s.kind in ledger_accounts.ACCOUNT_KINDS else "other_asset"
        found = account_match.match(
            account_match.SeenAccount(conn.institution_id, s.currency, kind, s.mask),
            conn.adapter,
            candidates,
        )
        if found.link_to is not None:
            target = found.link_to
            progress.counts["accounts_linked"] += 1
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
        )
        if s.closed:
            progress.closed.add(target)
        link_info.setdefault(target, (set(), set()))[1].add(conn.adapter)
        links[s.external_account_id] = LinkRow(
            conn.connection_id, s.external_account_id, target, s.mask, False, s.history_from, None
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
    for raw_id, item in raws:
        for fact in adapter.project(item):
            link = links.get(fact.external_account_id)
            if link is None or link.unlinked_at is not None:
                progress.counts["facts_unlinked"] += 1
                continue
            if isinstance(fact, TxnFact):
                txn = _txn_input(conn, link, raw_id, item, fact, source, currencies, progress)
                if txn is not None:
                    txns.append(txn)
            else:
                balances.append(_balance_input(conn, link, fact, source, currencies, progress))
    filtered = [b for b in balances if b.current.currency.code == currencies[b.account_id]]
    await apply(tx.ledger, ws.ids, txns, filtered, progress.report)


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
        touched = sorted(progress.report.accounts)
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
    return SyncOutcome(
        run_id, outcome.value, error.value if error else None, progress.totals(), state.status
    )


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
    )
    return report.open


async def _status_event(tx: Tx, conn: ConnectionRow, status: ConnStatus) -> None:
    await tx.store.emit(
        "connectivity.connection_status_changed",
        conn.connection_id,
        {"connection_id": str(conn.connection_id), "from": conn.status.value, "to": status.value},
    )


async def _changed_event(tx: Tx, report: ApplyReport) -> None:
    changed = report.txns_new + report.txns_updated + report.superseded
    if not changed or not report.accounts:
        return
    # Ids and dates only: consumers read the rows they need (no amounts in events).
    payload: dict[str, object] = {"account_ids": sorted(str(a) for a in report.accounts)}
    if report.first_day is not None and report.last_day is not None:
        payload["from"] = report.first_day.isoformat()
        payload["to"] = report.last_day.isoformat()
    await tx.store.emit("ledger.transactions_changed", min(report.accounts), payload)


# ------------------------------------------------------------------------------------ reproject


@dataclass(slots=True)
class ReprojectOutcome:
    raw_records: int = 0
    counts: dict[str, int] = field(default_factory=dict[str, int])


async def reproject(ws: Workspace, household_id: UUID, connection_id: UUID) -> ReprojectOutcome:
    """Decrypt every raw record of the connection, oldest first, and re-apply its facts.

    Deterministic and idempotent: rows that come out the same are not written (INV-04).
    Run after a parser fix, an `invert_amounts` fix or an accepted link suggestion.
    """
    out = ReprojectOutcome()
    progress = _Progress()
    after: tuple[datetime, UUID] | None = None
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
                plain = await tx.keys.open(
                    KeyPurpose.PAYLOAD,
                    r.key_version,
                    r.payload_enc,
                    raw_aad(household_id, connection_id, r.kind, r.external_id),
                )
                items.append((r.raw_id, _decode(r.kind, r.external_id, plain)))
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
    "reproject",
    "run_sync",
    "txn_id",
]
