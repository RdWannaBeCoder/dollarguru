"""The change feed never loses a change (docs/specs/M0.7.md §7).

An in-memory model of Postgres' transaction ids and snapshot xmin drives the real paging code
(`sync_page`): transactions start, write and commit or abort in any order, a client syncs at
random points with random page sizes, and at the end its replayed cache must equal the server.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from dollarguru.contexts.platform.application.sync import sync_page
from dollarguru.contexts.platform.domain.sync import SyncCursor

pytestmark = pytest.mark.property
ENTITY = "person"
KEYS = [f"k{i}" for i in range(4)]


@dataclass
class FakeDb:
    next_xid: int = 3
    committed: dict[str, int] = field(default_factory=dict[str, int])  # key -> value
    log: list[tuple[int, str]] = field(default_factory=list[tuple[int, str]])  # (xid, key)
    open: dict[int, list[tuple[str, int | None]]] = field(
        default_factory=dict[int, list[tuple[str, int | None]]]
    )

    def begin(self) -> int:
        xid = self.next_xid
        self.next_xid += 1
        self.open[xid] = []
        return xid

    def write(self, xid: int, key: str, value: int | None) -> None:
        self.open[xid].append((key, value))

    def finish(self, xid: int, commit: bool) -> None:
        writes = self.open.pop(xid)
        if commit:
            for key, value in writes:
                if value is None:
                    self.committed.pop(key, None)
                else:
                    self.committed[key] = value
                self.log.append((xid, key))


class FakeStore:
    def __init__(self, db: FakeDb) -> None:
        self.db = db

    async def epoch(self) -> str:
        return "e"

    async def horizon(self) -> int:
        return 0

    async def watermarks(self) -> tuple[int, int]:
        xmin = min(self.db.open, default=self.db.next_xid)
        return xmin, self.db.next_xid

    def _pending(self, since: int, hi: int) -> list[int]:
        return sorted(x for x, _ in self.db.log if since <= x < hi)

    async def bounds(
        self, since: int, hi: int, limit: int
    ) -> tuple[int | None, int | None, int | None]:
        xs = self._pending(since, hi)
        if not xs:
            return None, None, None
        boundary = xs[limit] if len(xs) > limit else None
        if boundary is None or boundary > xs[0]:
            return xs[0], boundary, None
        later = [x for x in xs if x > boundary]
        return xs[0], boundary, (later[0] if later else None)

    async def changed_keys(self, since: int, upper: int) -> dict[str, list[dict[str, str]]]:
        keys = sorted({k for x, k in self.db.log if since <= x < upper})
        return {ENTITY: [{"id": k} for k in keys]} if keys else {}

    async def rows_by_keys(self, entity: str, keys: list[dict[str, str]]) -> list[Any]:
        return [
            ({"id": k["id"]}, {"id": k["id"], "v": self.db.committed[k["id"]]})
            for k in keys
            if k["id"] in self.db.committed
        ]

    async def full_page(self, entity: str, after: dict[str, str] | None, limit: int) -> list[Any]:
        if entity != ENTITY:
            return []
        keys = sorted(k for k in self.db.committed if after is None or k > after["id"])[:limit]
        return [({"id": k}, {"id": k, "v": self.db.committed[k]}) for k in keys]


op = st.one_of(
    st.tuples(st.just("begin")),
    st.tuples(
        st.just("write"),
        st.integers(0, 7),
        st.sampled_from(KEYS),
        st.one_of(st.none(), st.integers(0, 99)),
    ),
    st.tuples(st.just("end"), st.integers(0, 7), st.booleans()),
    st.tuples(st.just("sync"), st.integers(1, 4)),
)


@settings(max_examples=300, deadline=None)
@given(st.lists(op, max_size=60))
def test_replayed_cache_equals_server(ops: list[tuple[Any, ...]]) -> None:
    asyncio.run(_run(ops))


async def _sync(
    store: FakeStore, cache: dict[str, int], cursor: str | None, limit: int
) -> str | None:
    while True:
        page = await sync_page(store, SyncCursor.decode(cursor) if cursor else None, limit)
        for row in page.changes.get(ENTITY, []):
            cache[row["id"]] = row["v"]
        for key in page.deletes.get(ENTITY, []):
            cache.pop(key["id"], None)
        cursor = page.cursor
        if not page.has_more:
            return cursor


async def _run(ops: list[tuple[Any, ...]]) -> None:
    db = FakeDb()
    store = FakeStore(db)
    cache: dict[str, int] = {}
    cursor: str | None = None
    for o in ops:
        live = sorted(db.open)
        if o[0] == "begin":
            db.begin()
        elif o[0] == "write" and live:
            db.write(live[o[1] % len(live)], o[2], o[3])
        elif o[0] == "end" and live:
            db.finish(live[o[1] % len(live)], o[2])
        elif o[0] == "sync":
            cursor = await _sync(store, cache, cursor, o[1])
    for xid in sorted(db.open):
        db.finish(xid, commit=True)
    await _sync(store, cache, cursor, 3)
    assert cache == db.committed
