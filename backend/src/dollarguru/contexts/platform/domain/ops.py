"""Ops records and restore-drill rules (docs/specs/M0.6.md §4.5, §4.7, §4.8). Pure: no I/O.

A backup writes a `BackupManifest` next to the dump: what the database looked like when it was
dumped (revision, per-table row counts, the head of every audit chain). The monthly drill restores
the dump somewhere else and `compare_manifest` says whether the restored database matches.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Self, cast

from dollarguru.contexts.platform.domain.audit import AuditError, check_safe_meta
from dollarguru.core.hashing import canonical_json

OpsKind = Literal["backup", "backup_copy", "drill", "deploy", "catch_up", "purge"]
OpsStatus = Literal["running", "ok", "failed"]
KINDS: tuple[OpsKind, ...] = ("backup", "backup_copy", "drill", "deploy", "catch_up", "purge")
MAX_DETAIL_BYTES = 16384
SYSTEM_CHAIN = "system"  # audit_log rows with household_id NULL


class OpsError(ValueError):
    """An ops record or manifest is invalid."""


def detail_json(detail: Mapping[str, object]) -> str:
    """The canonical JSON stored in `ops_run.detail`; refuses secrets and oversize details."""
    try:
        check_safe_meta(detail)
    except AuditError as exc:
        raise OpsError(str(exc)) from None
    text = canonical_json(dict(detail))
    if len(text.encode()) > MAX_DETAIL_BYTES:
        raise OpsError(f"ops detail is larger than {MAX_DETAIL_BYTES} bytes")
    return text


@dataclass(frozen=True, slots=True)
class BackupManifest:
    created_at: datetime
    alembic_revision: str
    server_version: str
    table_counts: Mapping[str, int]
    audit_heads: Mapping[str, str]  # household id (or "system") -> row_hash of its last row
    image: str = ""
    dump_sha256: str = ""
    extra: Mapping[str, str] = field(default_factory=lambda: cast(dict[str, str], {}))

    def to_json(self) -> str:
        return json.dumps(
            {
                "format": 1,
                "created_at": self.created_at.isoformat(),
                "alembic_revision": self.alembic_revision,
                "server_version": self.server_version,
                "image": self.image,
                "dump_sha256": self.dump_sha256,
                "table_counts": dict(sorted(self.table_counts.items())),
                "audit_heads": dict(sorted(self.audit_heads.items())),
                "extra": dict(sorted(self.extra.items())),
            },
            indent=2,
        )

    @classmethod
    def from_json(cls, text: str) -> Self:
        doc = cast(dict[str, object], json.loads(text))
        if doc.get("format") != 1:
            raise OpsError("unsupported backup manifest format")
        counts = cast(dict[str, int], doc["table_counts"])
        if not all(isinstance(v, int) and v >= 0 for v in counts.values()):
            raise OpsError("table counts must be non-negative integers")
        return cls(
            created_at=datetime.fromisoformat(str(doc["created_at"])),
            alembic_revision=str(doc["alembic_revision"]),
            server_version=str(doc["server_version"]),
            table_counts=counts,
            audit_heads=cast(dict[str, str], doc["audit_heads"]),
            image=str(doc.get("image", "")),
            dump_sha256=str(doc.get("dump_sha256", "")),
            extra=cast(dict[str, str], doc.get("extra", {})),
        )


@dataclass(frozen=True, slots=True)
class DrillProblem:
    check: str
    message: str


def compare_manifest(
    manifest: BackupManifest,
    *,
    table_counts: Mapping[str, int],
    audit_heads: Mapping[str, str],
) -> list[DrillProblem]:
    """What differs between the manifest and the restored database (empty list = identical).

    Tables a newer image added after the backup are ignored; tables the backup had must exist
    with the same number of rows, and every audit chain must end on the same hash.
    """
    problems: list[DrillProblem] = []
    for table, expected in sorted(manifest.table_counts.items()):
        actual = table_counts.get(table)
        if actual is None:
            problems.append(DrillProblem("row_counts", f"{table}: missing after restore"))
        elif actual != expected:
            problems.append(
                DrillProblem("row_counts", f"{table}: {actual} rows, backup had {expected}")
            )
    for chain, head in sorted(manifest.audit_heads.items()):
        got = audit_heads.get(chain)
        if got != head:
            problems.append(DrillProblem("audit_heads", f"audit chain {chain}: head differs"))
    extra_chains = sorted(set(audit_heads) - set(manifest.audit_heads))
    if extra_chains:
        problems.append(
            DrillProblem("audit_heads", f"{len(extra_chains)} audit chain(s) not in the backup")
        )
    return problems
