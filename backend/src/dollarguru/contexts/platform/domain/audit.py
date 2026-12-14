"""Audit entries (NFR-006, docs/01 §11 AuditLog).

The hash chain itself is computed by the database (migration 0001_core, `audit_log_chain`), so
concurrent writers serialise and the app cannot forge a hash. This module validates what goes
in: `meta` must never carry secrets, account numbers or document text (CLAUDE.md #7).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from dollarguru.core.errors import DomainError
from dollarguru.core.hashing import canonical_json

MAX_META_BYTES = 4096

# A key is sensitive if one of its words (split on non-alphanumerics) is in _WORDS, or it
# contains one of _PHRASES. Lower-cased first.
_WORDS = frozenset(
    {
        "token",
        "tokens",
        "password",
        "passwd",
        "secret",
        "credential",
        "credentials",
        "pan",
        "sin",
        "ssn",
        "content",
        "body",
        "iban",
    }
)
_PHRASES = ("account_number", "accountnumber", "card_number", "cardnumber", "document_text")


class AuditError(DomainError):
    """An audit entry would store something it must not."""


def _is_sensitive(key: str) -> bool:
    k = re.sub(r"[^a-z0-9]+", "_", key.lower())
    return any(w in _WORDS for w in k.split("_")) or any(p in k for p in _PHRASES)


def _check_meta(value: object, path: str) -> None:
    if isinstance(value, Mapping):
        for k, v in value.items():  # pyright: ignore[reportUnknownVariableType]
            key = str(k)  # pyright: ignore[reportUnknownArgumentType]
            if _is_sensitive(key):
                raise AuditError(f"audit meta key {path}{key!r} looks sensitive; leave it out")
            _check_meta(v, f"{path}{key}.")
    elif isinstance(value, list | tuple):
        for item in value:  # pyright: ignore[reportUnknownVariableType]
            _check_meta(item, path)


def check_safe_meta(value: Mapping[str, object]) -> None:
    """Refuse secret-looking keys anywhere in `value` (also used for ops run details, M0.6)."""
    _check_meta(value, "")


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """One audited action. `actor` is 'user:<id>', 'system:<job>', 'agent:<session>' or similar."""

    actor: str
    action: str
    target_kind: str | None = None
    target_id: str | None = None
    before_hash: str | None = None
    after_hash: str | None = None
    meta: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not self.actor.strip() or not self.action.strip():
            raise AuditError("audit actor and action are required")
        _check_meta(self.meta, "")
        if len(self.meta_json().encode()) > MAX_META_BYTES:
            raise AuditError(f"audit meta is larger than {MAX_META_BYTES} bytes")

    def meta_json(self) -> str:
        return canonical_json(dict(self.meta))


@dataclass(frozen=True, slots=True)
class ChainRow:
    """A stored audit row with the hash the database recomputes for it."""

    id: int
    prev_hash: str | None
    row_hash: str
    recomputed_hash: str


@dataclass(frozen=True, slots=True)
class ChainCheck:
    ok: bool
    rows_checked: int
    first_bad_id: int | None = None
    reason: str | None = None


def check_chain(rows: list[ChainRow]) -> ChainCheck:
    """Walk one household's chain in id order and report the first broken link."""
    prev: str | None = None
    for n, row in enumerate(rows):
        if row.prev_hash != prev:
            return ChainCheck(False, n, row.id, "prev_hash does not match the previous row")
        if row.row_hash != row.recomputed_hash:
            return ChainCheck(False, n, row.id, "row_hash does not match the row's content")
        prev = row.row_hash
    return ChainCheck(True, len(rows))


REDACTED = "[redacted]"


def display_meta(meta: Mapping[str, object]) -> dict[str, object]:
    """A copy of stored `meta` safe to show: sensitive-looking keys are masked (M0.8 viewer).

    Writers already refuse such keys (`AuditEntry`); this is defence in depth for rows written
    by SQL functions or before a rule existed.
    """
    out: dict[str, object] = {}
    for key, value in meta.items():
        if _is_sensitive(key):
            out[key] = REDACTED
        elif isinstance(value, Mapping):
            out[key] = display_meta(value)  # pyright: ignore[reportUnknownArgumentType]
        else:
            out[key] = value
    return out
