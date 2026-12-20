"""Serve one page of the app's change feed (docs/specs/M0.7.md §3).

A request with no cursor starts a full snapshot: the watermark `hi` is taken first, then every
synced table is paged by key. Anything that changes while the snapshot is paged has a change xid
at or above `hi`, so the first incremental read after the snapshot delivers it again (rows are
upserts, so receiving one twice is harmless). Incremental reads return every key logged with
since <= xid < upper and the current row for each, or a delete when the row is gone.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from dollarguru.contexts.platform.domain.sync import (
    SYNC_SCHEMA,
    FullPosition,
    SyncCursor,
    check_continuable,
    entities_for,
    page_upper_bound,
)

type Key = dict[str, str]
type Row = dict[str, Any]


class SyncStore(Protocol):
    async def epoch(self) -> str: ...
    async def horizon(self) -> int: ...
    async def watermarks(self) -> tuple[int, int]: ...
    async def bounds(
        self, since: int, hi: int, limit: int
    ) -> tuple[int | None, int | None, int | None]: ...
    async def changed_keys(self, since: int, upper: int) -> dict[str, list[Key]]: ...
    async def rows_by_keys(self, entity: str, keys: list[Key]) -> list[tuple[Key, Row]]: ...
    async def full_page(
        self, entity: str, after: Key | None, limit: int
    ) -> list[tuple[Key, Row]]: ...


@dataclass(slots=True)
class SyncPage:
    cursor: str
    has_more: bool
    changes: dict[str, list[Row]] = field(default_factory=dict[str, list[Row]])
    deletes: dict[str, list[Key]] = field(default_factory=dict[str, list[Key]])


async def sync_page(
    store: SyncStore, cursor: SyncCursor | None, limit: int, schema: int = SYNC_SCHEMA
) -> SyncPage:
    """Raises SyncResetRequiredError when `cursor` cannot be continued under `schema`."""
    entities = entities_for(schema)
    epoch = await store.epoch()
    xmin, xmax = await store.watermarks()
    if cursor is None:
        return await _full(
            store, SyncCursor(epoch, schema, xmin, FullPosition(0, None)), limit, entities
        )
    check_continuable(cursor, epoch, xmax, await store.horizon(), schema)
    if cursor.full is not None:
        return await _full(store, cursor, limit, entities)
    return await _incremental(store, cursor, xmin, limit, entities)


async def _full(
    store: SyncStore, cursor: SyncCursor, limit: int, entities: tuple[str, ...]
) -> SyncPage:
    position = cursor.full or FullPosition(0, None)
    page = SyncPage(cursor="", has_more=False)
    entity, after = position.entity, position.after
    budget = limit
    while entity < len(entities):
        name = entities[entity]
        rows = await store.full_page(name, after, budget)
        if rows:
            page.changes.setdefault(name, []).extend(doc for _, doc in rows)
        budget -= len(rows)
        if budget <= 0:
            page.cursor = SyncCursor(
                cursor.epoch, cursor.schema, cursor.xid, FullPosition(entity, rows[-1][0])
            ).encode()
            page.has_more = True
            return page
        entity, after = entity + 1, None
    page.cursor = SyncCursor(cursor.epoch, cursor.schema, cursor.xid).encode()
    return page


async def _incremental(
    store: SyncStore, cursor: SyncCursor, hi: int, limit: int, entities: tuple[str, ...]
) -> SyncPage:
    since = cursor.xid
    first, boundary, after = await store.bounds(since, hi, limit)
    upper, has_more = page_upper_bound(first, boundary, after, hi)
    page = SyncPage(
        cursor=SyncCursor(cursor.epoch, cursor.schema, max(upper, since)).encode(),
        has_more=has_more,
    )
    if first is None:
        return page
    changed = await store.changed_keys(since, upper)
    for name in entities:  # parents first, same as the snapshot
        keys = changed.get(name)
        if not keys:
            continue
        found = await store.rows_by_keys(name, keys)
        if found:
            page.changes[name] = [doc for _, doc in found]
        present = {_freeze(k) for k, _ in found}
        gone = [k for k in keys if _freeze(k) not in present]
        if gone:
            page.deletes[name] = gone
    return page


def _freeze(key: Key) -> tuple[tuple[str, str], ...]:
    return tuple(sorted(key.items()))
