"""Manual accounts, balances and transactions behind the API and console (FR-005, M1.2 §3.9).

Thin: each call opens one household transaction, runs the ledger's manual-entry service, audits
and tells /v1/sync consumers which accounts changed. Ledger errors keep their codes.
"""

from __future__ import annotations

from datetime import date
from uuid import UUID

from dollarguru.contexts.connectivity.application.ports import Tx, Workspace
from dollarguru.contexts.ledger.application import manual
from dollarguru.contexts.ledger.application.events import TRANSACTIONS_CHANGED, changed_rows
from dollarguru.contexts.platform.application.audit import AuditEntry, record
from dollarguru.core.money import Money

ManualAccount = manual.ManualAccount
ManualTxn = manual.ManualTxn


async def _audit(tx: Tx, actor: str, action: str, kind: str, target: UUID, **meta: str) -> None:
    await record(tx.audit, AuditEntry(actor, action, kind, str(target), meta=meta))


async def _changed(tx: Tx, account_id: UUID, *txn_ids: UUID) -> None:
    payload = await changed_rows(tx.ledger, txn_ids)
    await tx.store.emit(
        TRANSACTIONS_CHANGED, account_id, {**payload, "account_ids": [str(account_id)]}
    )


async def create_account(
    ws: Workspace, household_id: UUID, spec: manual.ManualAccount, *, actor: str
) -> UUID:
    now = ws.clock.now()
    async with ws.tx(household_id) as tx:
        account_id = await manual.create_account(tx.ledger, ws.ids, spec, today=now.date())
        await _audit(
            tx, actor, "account.create_manual", "account", account_id, account_kind=spec.kind
        )
    return account_id


async def add_balance(
    ws: Workspace, household_id: UUID, account_id: UUID, amount: Money, on: date, *, actor: str
) -> None:
    now = ws.clock.now()
    async with ws.tx(household_id) as tx:
        await manual.add_balance(tx.ledger, account_id, amount, on, today=now.date())
        await _audit(tx, actor, "account.balance_snapshot", "account", account_id, on=str(on))
        await _changed(tx, account_id)


async def add_transaction(
    ws: Workspace, household_id: UUID, spec: manual.ManualTxn, *, actor: str
) -> tuple[UUID, int]:
    now = ws.clock.now()
    async with ws.tx(household_id) as tx:
        txn_id, held = await manual.add_transaction(tx.ledger, ws.ids, spec, now=now)
        await _audit(tx, actor, "txn.create_manual", "txn", txn_id)
        await _changed(tx, spec.account_id, txn_id)
    return txn_id, held


async def correct_transaction(
    ws: Workspace, household_id: UUID, txn_id: UUID, spec: manual.ManualTxn, *, actor: str
) -> UUID:
    now = ws.clock.now()
    async with ws.tx(household_id) as tx:
        new_id = await manual.correct_transaction(tx.ledger, ws.ids, txn_id, spec, now=now)
        await _audit(tx, actor, "txn.correct_manual", "txn", txn_id, replaced_by=str(new_id))
        await _changed(tx, spec.account_id, txn_id, new_id)
    return new_id


async def void_transaction(ws: Workspace, household_id: UUID, txn_id: UUID, *, actor: str) -> None:
    now = ws.clock.now()
    async with ws.tx(household_id) as tx:
        row = await tx.ledger.manual_txn(txn_id)
        await manual.void_transaction(tx.ledger, txn_id, now=now)
        await _audit(tx, actor, "txn.void_manual", "txn", txn_id)
        if row is not None:
            await _changed(tx, row.account_id, txn_id)
