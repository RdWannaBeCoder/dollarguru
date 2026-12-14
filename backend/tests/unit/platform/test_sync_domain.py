"""Cursor format and page bounds of the change feed (docs/specs/M0.7.md §3)."""

from __future__ import annotations

import pytest

from dollarguru.contexts.platform.domain.sync import (
    ENTITIES,
    SYNC_SCHEMA,
    FullPosition,
    SyncCursor,
    SyncCursorError,
    SyncResetRequiredError,
    check_continuable,
    page_upper_bound,
)


@pytest.mark.parametrize(
    "cursor",
    [
        SyncCursor("e.1", SYNC_SCHEMA, 0),
        SyncCursor("e.1", SYNC_SCHEMA, 2**63, FullPosition(3, {"id": "x"})),
        SyncCursor("e.1", SYNC_SCHEMA, 7, FullPosition(0, None)),
    ],
)
def test_cursor_round_trip(cursor: SyncCursor) -> None:
    assert SyncCursor.decode(cursor.encode()) == cursor


@pytest.mark.parametrize(
    "token",
    [
        "",
        "x" * 3000,
        "!!!",
        "bm90IGpzb24",
        "eyJ2IjoyfQ",
        "eyJ2IjoxfQ",
        SyncCursor("e", 1, 1, FullPosition(len(ENTITIES), None)).encode(),
    ],
)
def test_bad_cursors_are_refused(token: str) -> None:
    with pytest.raises(SyncCursorError):
        SyncCursor.decode(token)


def test_reset_on_epoch_schema_or_future_xid() -> None:
    ok = SyncCursor("e", SYNC_SCHEMA, 10)
    check_continuable(ok, "e", 10)
    for bad, epoch, xmax in (
        (ok, "other", 10),
        (SyncCursor("e", SYNC_SCHEMA + 1, 10), "e", 10),
        (ok, "e", 9),
    ):
        with pytest.raises(SyncResetRequiredError):
            check_continuable(bad, epoch, xmax)


def test_page_bounds_never_split_a_transaction() -> None:
    assert page_upper_bound(None, None, None, 50) == (50, False)
    assert page_upper_bound(5, None, None, 50) == (50, False)
    assert page_upper_bound(5, 9, None, 50) == (9, True)
    assert page_upper_bound(5, 5, 8, 50) == (8, True)  # oversize transaction sent whole
    assert page_upper_bound(5, 5, None, 50) == (50, False)
