"""The fixture adapter: replays the synthetic Rivera household as a provider (spec §3.1, Q8).

Dev and test only. `entrypoints/` registers it only when DG_ENV is `dev` or `test`, and prod
startup refuses DG_ADAPTER_OVERRIDES, so it can never serve a real connection. It reads the
Rivera YAML (fictional data) and serves, per seeded connection, the linked accounts, their
transactions and their latest balance as Plaid-shaped raw items, in pages.

Tests script failures with `fail(connection_id, after_pages, code)` to exercise the backoff,
re-auth and resume paths.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from dollarguru.contexts.connectivity.domain.adapter import (
    AccountSeen,
    AdapterError,
    BalanceFact,
    Capability,
    FetchContext,
    FetchPage,
    LedgerFact,
    RawItem,
    RepairAction,
    TxnFact,
    default_repair,
)
from dollarguru.core.currency import DEFAULT_CURRENCIES
from dollarguru.core.money import Money
from dollarguru.engines.connection_health import DEFAULT_MIN_REFRESH, ErrorCode

FIXTURE_VERSION = "fixture/1"
PAGE_SIZE = 25


@dataclass(frozen=True, slots=True)
class _Fault:
    after_pages: int
    code: ErrorCode


def rivera_routes(
    data: Mapping[str, Any], variants: Sequence[str | None] = (None, "b")
) -> dict[UUID, str]:
    """Connection id -> seed connection key, for each Rivera variant (ids as the seed loader
    derives them: uuid5 of the fixture namespace, per variant)."""
    base = uuid.UUID(str(data["meta"]["id_namespace"]))
    out: dict[UUID, str] = {}
    for variant in variants:
        ns = uuid.uuid5(base, f"variant:{variant}") if variant else base
        for c in data["connections"]:
            out[uuid.uuid5(ns, f"connection:{c['key']}")] = str(c["key"])
    return out


def _iso(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, 12, tzinfo=UTC).isoformat()
    return datetime.fromisoformat(str(value)).isoformat()


class FixtureAdapter:
    kind = "fixture"
    version = FIXTURE_VERSION
    capabilities = frozenset({Capability.TXNS, Capability.BALANCES})
    min_refresh = DEFAULT_MIN_REFRESH

    def __init__(
        self,
        data: Mapping[str, Any],
        routes: Mapping[UUID, str] | None = None,
        page_size: int = PAGE_SIZE,
        min_refresh: timedelta | None = None,
    ) -> None:
        self._data = data
        self._routes = dict(routes if routes is not None else rivera_routes(data))
        self._page_size = page_size
        self._faults: dict[UUID, _Fault] = {}
        if min_refresh is not None:
            self.min_refresh = min_refresh

    # -------------------------------------------------------------- scripting (tests)

    def route(self, connection_id: UUID, connection_key: str) -> None:
        self._routes[connection_id] = connection_key

    def fail(self, connection_id: UUID, after_pages: int, code: ErrorCode) -> None:
        self._faults[connection_id] = _Fault(after_pages, code)

    def heal(self, connection_id: UUID) -> None:
        self._faults.pop(connection_id, None)

    # -------------------------------------------------------------- SourceAdapter

    def _items(self, key: str) -> tuple[list[AccountSeen], list[RawItem]]:
        accounts: list[AccountSeen] = []
        items: list[RawItem] = []
        ext_by_acct: dict[str, str] = {}
        for a in self._data["accounts"]:
            link = a.get("link")
            if not link or link["connection"] != key:
                continue
            ext = str(link["external_id"])
            ext_by_acct[a["key"]] = ext
            currency = str(a.get("currency", "CAD"))
            accounts.append(
                AccountSeen(
                    external_account_id=ext,
                    name=str(a["name"]),
                    kind=str(a["kind"]),
                    currency=currency,
                    mask=str(link.get("mask")) if link.get("mask") else None,
                    subtype=a.get("subtype"),
                    history_from=date(2025, 12, 12),
                )
            )
            latest = max(a["balances"], key=_iso)
            items.append(
                RawItem(
                    kind="balance",
                    external_id=f"{ext}@{_iso(latest)}",
                    payload={
                        "account": ext,
                        "as_of": _iso(latest),
                        "current": str(a["balances"][latest]),
                        "currency": currency,
                    },
                    observed_at=datetime.fromisoformat(_iso(latest)),
                )
            )
        currencies = {
            ext_by_acct[k]: str(a.get("currency", "CAD"))
            for a in self._data["accounts"]
            if (k := a["key"]) in ext_by_acct
        }
        for t in self._data["transactions"]:
            ext = ext_by_acct.get(t["acct"])
            if ext is None:
                continue
            posted = t.get("date")
            at = t.get("at")
            payload: dict[str, object] = {
                "account": ext,
                "id": str(t["key"]),
                "amount": str(t["amt"]),
                "currency": currencies[ext],
                "name": str(t["desc"]),
                "date": posted.isoformat() if isinstance(posted, date) else posted,
                "authorized": _iso(at) if at else None,
                "pending": posted is None,
                "kind": t.get("kind"),
            }
            observed = datetime.fromisoformat(_iso(at or posted or "2026-12-12T14:41:00+00:00"))
            items.append(
                RawItem(
                    kind="txn", external_id=str(t["key"]), payload=payload, observed_at=observed
                )
            )
        return accounts, items

    async def fetch(self, ctx: FetchContext, cursor: str | None) -> AsyncIterator[FetchPage]:
        key = self._routes.get(ctx.connection_id)
        if key is None:
            raise AdapterError(ErrorCode.AUTH_REQUIRED, "fixture has no route for this connection")
        accounts, items = self._items(key)
        start = int(cursor or 0)
        fault = self._faults.get(ctx.connection_id)
        # Nothing new still yields one empty page, so the run commits its (unchanged) cursor.
        offsets = list(range(start, len(items), self._page_size)) or [start]
        for served, offset in enumerate(offsets):
            if fault is not None and served >= fault.after_pages:
                raise AdapterError(fault.code, f"scripted {fault.code.value}")
            chunk = items[offset : offset + self._page_size]
            yield FetchPage(chunk, accounts, str(offset + len(chunk)))

    def repair(self, error: ErrorCode | None) -> RepairAction:
        return default_repair(error)

    def project(self, item: RawItem) -> Sequence[LedgerFact]:
        p = item.payload
        currency = DEFAULT_CURRENCIES.resolve(str(p["currency"]))
        if item.kind == "balance":
            return [
                BalanceFact(
                    external_account_id=str(p["account"]),
                    as_of=datetime.fromisoformat(str(p["as_of"])),
                    current=Money.of(str(p["current"]), currency),
                )
            ]
        if item.kind != "txn":
            return []
        posted = p.get("date")
        authorized = p.get("authorized")
        return [
            TxnFact(
                external_account_id=str(p["account"]),
                external_id=str(p["id"]),
                amount=Money.of(str(p["amount"]), currency),
                description=str(p["name"]),
                posted_on=date.fromisoformat(str(posted)) if posted else None,
                authorized_at=datetime.fromisoformat(str(authorized)) if authorized else None,
                pending_ref=str(p["pending_id"]) if p.get("pending_id") else None,
                kind=str(p["kind"]) if p.get("kind") else None,
            )
        ]
