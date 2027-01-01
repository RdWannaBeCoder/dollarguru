"""The `file` source adapter: committed statement imports (docs/specs/M1.2.md §3.7).

`fetch` reads the connection's committed import batches after the cursor (the last batch `seq`
read), one page per batch, through a `BatchSource` the worker wiring provides (it decrypts with
the household's key). `project` is pure: a `statement_line` becomes a transaction (on an
investment account only when money crosses the account's edge, M1.4 §3.2), a `balance` the
statement's closing balance, and a `holding` nothing until M2.1. There is no schedule and nothing
to repair but importing a newer statement.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

from dollarguru.contexts.connectivity.domain.adapter import (
    AdapterError,
    BalanceFact,
    Capability,
    FetchContext,
    FetchPage,
    LedgerFact,
    RawItem,
    RepairAction,
    RepairKind,
    TxnFact,
)
from dollarguru.core.money import Money
from dollarguru.core.provenance import Certainty
from dollarguru.engines import investment_flows
from dollarguru.engines.connection_health import ErrorCode
from dollarguru.engines.investment_flows import Activity


class BatchSource(Protocol):
    async def __call__(
        self, household_id: UUID, connection_id: UUID, after_seq: int
    ) -> Sequence[FetchPage]: ...


class FileAdapter:
    kind = "file"
    version = "file@2"
    capabilities = frozenset({Capability.TXNS, Capability.BALANCES, Capability.STATEMENTS})
    min_refresh = timedelta(0)

    def __init__(self, source: BatchSource | None = None) -> None:
        self.source = source  # bound by the worker wiring; the API never fetches

    async def fetch(self, ctx: FetchContext, cursor: str | None) -> AsyncIterator[FetchPage]:
        if self.source is None:
            raise AdapterError(ErrorCode.INTERNAL, "file adapter has no batch source")
        try:
            after = int(cursor) if cursor else 0
        except ValueError as exc:
            raise AdapterError(ErrorCode.INTERNAL, "bad file cursor") from exc
        for page in await self.source(ctx.household_id, ctx.connection_id, after):
            yield page

    def repair(self, error: ErrorCode | None) -> RepairAction:
        del error
        return RepairAction(RepairKind.IMPORT_FALLBACK, "Import a newer statement.")

    def project(self, item: RawItem) -> Sequence[LedgerFact]:
        p: Any = item.payload
        if item.kind == "statement_line":
            return _project_line(p)
        if item.kind == "balance":
            available = p.get("available")
            return [
                BalanceFact(
                    external_account_id=str(p["account"]),
                    as_of=datetime.fromisoformat(p["as_of"]),
                    current=Money.from_json(p["current"]),
                    available=None if available is None else Money.from_json(available),
                    certainty=Certainty.VERIFIED if p.get("verified") else Certainty.REPORTED,
                    source_ref=f"import:{p['batch']}|{p['account']}",
                )
            ]
        return []


def _project_line(p: Any) -> Sequence[LedgerFact]:
    row = TxnFact(
        external_account_id=str(p["account"]),
        external_id=str(p["id"]),
        amount=Money.from_json(p["amount"]),
        description=str(p["description"]),
        posted_on=date.fromisoformat(p["posted_on"]),
        # Rows Claude read are the person's reviewed reading, not the bank's own data.
        certainty=Certainty.ESTIMATED if p.get("estimated") else Certainty.REPORTED,
    )
    if p.get("activity") is None:
        return [row]
    booked = investment_flows.book(
        Activity(p["activity"]),
        row.amount,
        row.description,
        from_outside=bool(p.get("from_outside")),
    ).value
    if booked is None:
        return []
    return [
        replace(
            row,
            amount=booked.amount,
            kind="transfer",
            provider_category=booked.code,
            provider_confidence="VERY_HIGH",  # a person reviewed what this row is
        )
    ]
