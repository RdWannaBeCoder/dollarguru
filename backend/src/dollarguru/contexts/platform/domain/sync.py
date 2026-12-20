"""The app's change feed: entities, cursors and paging rules (docs/specs/M0.7.md §3).

Pure: no I/O. The cursor is opaque to clients (base64url JSON). It carries the server epoch, the
sync schema version, an exclusive transaction-id watermark and, while a full snapshot is being
paged, the position inside it. It is not signed: a forged cursor only hurts its caller, and RLS
bounds what any caller can read.
"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass

# The newest schema. A client asks for the schema it understands (`?schema=`, default 1, the
# M0.7 shape) and gets only that schema's entities, so an installed app build never receives a
# key its generated decoder rejects. A cursor is bound to its schema: asking for another one
# means a resync (410).
SYNC_SCHEMA = 2  # 2: M1.1 adds connections, links, sync runs, txns, balances, reviews

# The synced entities in snapshot order (parents before children, so a client applying a page
# never sees a child whose parent it lacks). Migrations 0007_sync and 0008_connectivity install a
# sync_log trigger on exactly these tables; an integration test compares the two lists.
ENTITIES: tuple[str, ...] = (
    "currency",
    "institution",
    "institution_notice",
    "category",
    "fx_rate",
    "household",
    "person",
    "membership",
    "account",
    "account_ownership",
    "consent",
    "connection",
    "provider_account_link",
    "sync_run",
    "txn",
    "balance_observation",
    "txn_duplicate_review",
    "data_quality_finding",
    "link_suggestion",
)

# Schema 1 (M0.7): what TestFlight builds 0.1.0 (1) and (2) decode.
SCHEMA_1_ENTITIES: tuple[str, ...] = (
    "currency",
    "institution",
    "category",
    "fx_rate",
    "household",
    "person",
    "membership",
    "account",
    "account_ownership",
    "consent",
)
SCHEMA_ENTITIES: dict[int, tuple[str, ...]] = {1: SCHEMA_1_ENTITIES, 2: ENTITIES}


def entities_for(schema: int) -> tuple[str, ...]:
    try:
        return SCHEMA_ENTITIES[schema]
    except KeyError:
        raise SyncCursorError(f"unknown sync schema {schema}") from None


MAX_LIMIT = 1000
DEFAULT_LIMIT = 500
MAX_CURSOR_LENGTH = 2048


class SyncCursorError(ValueError):
    """The cursor is not one this server issued (malformed)."""


class SyncResetRequiredError(Exception):
    """The cursor is valid but can no longer be continued: the client must drop its cache and
    start a full snapshot (restore onto another cluster, schema bump, future watermark)."""


@dataclass(frozen=True, slots=True)
class FullPosition:
    """Where a paged full snapshot stopped: entity index and the last key sent in it."""

    entity: int
    after: dict[str, str] | None


@dataclass(frozen=True, slots=True)
class SyncCursor:
    epoch: str
    schema: int
    xid: int  # exclusive lower bound for the next incremental read
    full: FullPosition | None = None

    def encode(self) -> str:
        doc: dict[str, object] = {"v": 1, "e": self.epoch, "s": self.schema, "x": str(self.xid)}
        if self.full is not None:
            doc["f"] = [self.full.entity, self.full.after]
        raw = json.dumps(doc, separators=(",", ":"), sort_keys=True).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    @staticmethod
    def decode(token: str) -> SyncCursor:
        if not token or len(token) > MAX_CURSOR_LENGTH:
            raise SyncCursorError("bad cursor")
        try:
            raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
            doc = json.loads(raw)
            if not isinstance(doc, dict) or doc.get("v") != 1:
                raise SyncCursorError("bad cursor")
            epoch, schema, xid = doc["e"], doc["s"], int(doc["x"])
            if not isinstance(epoch, str) or not isinstance(schema, int) or xid < 0:
                raise SyncCursorError("bad cursor")
            full = None
            if "f" in doc:
                entity, after = doc["f"]
                if not isinstance(entity, int) or not 0 <= entity < len(ENTITIES):
                    raise SyncCursorError("bad cursor")
                if after is not None and not (
                    isinstance(after, dict)
                    and all(isinstance(k, str) and isinstance(v, str) for k, v in after.items())
                ):
                    raise SyncCursorError("bad cursor")
                full = FullPosition(entity, after)
        except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SyncCursorError("bad cursor") from exc
        except (KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, SyncCursorError):
                raise
            raise SyncCursorError("bad cursor") from exc
        return SyncCursor(epoch, schema, xid, full)


def check_continuable(
    cursor: SyncCursor, epoch: str, xmax: int, horizon: int = 0, schema: int = SYNC_SCHEMA
) -> None:
    """Refuse a cursor from another epoch or schema, one ahead of every transaction this server
    has started (only possible after a restore that kept the epoch row), or one older than the
    compaction horizon (its log rows are gone, M1.1)."""
    if (
        cursor.epoch != epoch
        or cursor.schema != schema
        or cursor.xid > xmax
        or cursor.xid < horizon
    ):
        raise SyncResetRequiredError("sync_reset_required")


def page_upper_bound(
    first: int | None, boundary: int | None, after_boundary: int | None, hi: int
) -> tuple[int, bool]:
    """Exclusive upper bound for one incremental page, never splitting a transaction.

    `first` is the lowest pending change xid, `boundary` the xid of the change just past the
    page limit (None when everything fits) and `after_boundary` the next higher xid below `hi`.
    Returns (upper, has_more).
    """
    if first is None or boundary is None:
        return hi, False
    if boundary > first:
        return boundary, True
    # One transaction is bigger than a page: send it whole.
    return (after_boundary, True) if after_boundary is not None else (hi, False)
