"""What Plaid's investment products return for a household (docs/specs/M1.4.md §3.3).

Counts and codes only, so the person can paste the answer: how each optional call last answered,
and how many accounts, activities and holdings there are of each type. Of names, only the bank's.
Nothing calls Plaid: everything comes from the sync runs and the stored raw records.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from dollarguru.contexts.connectivity.application.ports import ConnectionRow, Workspace
from dollarguru.contexts.connectivity.application.sync import REPROJECT_BATCH, open_raw
from dollarguru.contexts.connectivity.domain import plaid as wire
from dollarguru.contexts.connectivity.domain.adapter import RawItem
from dollarguru.engines.investment_flows import plaid_activity


def _label(type_: object, subtype: object) -> str:
    return f"{type_ or 'missing'} / {subtype or 'missing'}"


def _activities(items: Mapping[str, RawItem]) -> list[dict[str, object]]:
    rows: Counter[str] = Counter()
    booked: Counter[str] = Counter()
    unknown: set[str] = set()
    for item in items.values():
        t: Any = item.payload.get("activity") or {}
        label = _label(t.get("type"), t.get("subtype"))
        rows[label] += 1
        booked[label] += len(wire.project(item))
        if plaid_activity(t.get("type"), t.get("subtype")) is None:
            unknown.add(label)
    return [
        {"type": k, "rows": n, "in_ledger": booked[k], "recognised": k not in unknown}
        for k, n in sorted(rows.items())
    ]


def _count(labels: list[str]) -> dict[str, int]:
    return dict(sorted(Counter(labels).items()))


async def _latest(
    ws: Workspace, household_id: UUID, connection_id: UUID
) -> dict[str, dict[str, RawItem]]:
    """The newest record per thing: balances per account, holdings per account and security."""
    out: dict[str, dict[str, RawItem]] = {"balance": {}, "holding": {}, "activity": {}}
    after = None
    while True:
        async with ws.tx(household_id) as tx:
            rows = await tx.store.raw_records(connection_id, after, REPROJECT_BATCH)
            for r in rows:
                if r.kind in out:
                    item = await open_raw(tx, household_id, connection_id, r)
                    # "<thing>@<day>" for balances and holdings; oldest first, so the last wins.
                    out[r.kind][r.external_id.rpartition("@")[0] or r.external_id] = item
        if not rows:
            return out
        after = (rows[-1].received_at, rows[-1].raw_id)


async def investments(ws: Workspace, household_id: UUID) -> list[dict[str, object]]:
    async with ws.tx(household_id) as tx:
        found: list[ConnectionRow] = [
            c for c in await tx.store.connections() if c.adapter == "plaid"
        ]
        calls = {c.connection_id: await tx.store.product_results(c.connection_id) for c in found}
    report: list[dict[str, object]] = []
    for c in found:
        latest = await _latest(ws, household_id, c.connection_id)
        accounts = [i.payload for i in latest["balance"].values()]
        securities: list[Any] = [
            i.payload.get("security") or {} for i in latest["holding"].values()
        ]
        report.append(
            {
                "bank": c.institution_name or c.display_name or "unknown",
                "calls": {
                    product: {"result": code, "on": at.date().isoformat()}
                    for product, (code, at) in sorted(calls[c.connection_id].items())
                },
                "accounts": _count([_label(a.get("type"), a.get("subtype")) for a in accounts]),
                "activity": _activities(latest["activity"]),
                "holdings": _count([str(s.get("type") or "missing") for s in securities]),
            }
        )
    return report


__all__ = ["investments"]
