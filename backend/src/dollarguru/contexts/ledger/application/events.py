"""The ledger's outbox event (ADR-005): which accounts and days changed.

Ids and dates only: consumers read the rows they need, and no amount or description leaves the
household's own tables.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Protocol
from uuid import UUID

TRANSACTIONS_CHANGED = "ledger.transactions_changed"


def changed_payload(
    accounts: Iterable[UUID], first_day: date | None, last_day: date | None
) -> dict[str, object]:
    payload: dict[str, object] = {"account_ids": sorted(str(a) for a in accounts)}
    if first_day is not None and last_day is not None:
        payload["from"] = first_day.isoformat()
        payload["to"] = last_day.isoformat()
    return payload


class Places(Protocol):
    async def txn_place(self, txn_id: UUID) -> tuple[UUID, date | None] | None:
        """The account and day of a row, whatever its state."""
        ...


async def changed_rows(store: Places, txn_ids: Iterable[UUID]) -> dict[str, object]:
    """The payload for a change to exactly these rows."""
    places = [p for t in txn_ids if (p := await store.txn_place(t)) is not None]
    days = [day for _, day in places if day is not None]
    return changed_payload(
        {account for account, _ in places}, min(days, default=None), max(days, default=None)
    )
