"""Load the system reference data (docs/specs/M0.5.md §4.4).

Run as dg_owner in system scope, after migrations, on every deploy. Idempotent: a second load of
the same files changes nothing. Never deletes: a key that disappears from the files without being
listed under `retired:` stops the load, because user data may point at it.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from importlib import resources
from typing import Protocol

import yaml

from dollarguru.contexts.platform.application.audit import AuditStore, record
from dollarguru.contexts.platform.domain.audit import AuditEntry
from dollarguru.contexts.platform.domain.refdata import (
    CategoryFile,
    CategoryRow,
    CurrencyFile,
    CurrencySeed,
    InstitutionFile,
    InstitutionSeed,
    LoadReport,
    MerchantFile,
    MerchantSeed,
    RefdataError,
    ReferenceData,
)

FILES = ("currencies.yaml", "institutions.yaml", "categories.yaml", "merchants.yaml")


class RefdataStore(Protocol):
    async def upsert_currency(self, c: CurrencySeed) -> bool | None: ...
    async def upsert_institution(self, i: InstitutionSeed) -> bool | None: ...
    async def upsert_category(self, c: CategoryRow) -> bool | None: ...
    async def upsert_merchant(self, m: MerchantSeed) -> bool | None: ...
    async def archive_category(self, key: str) -> bool: ...
    async def owned_keys(self, kind: str) -> set[str]: ...


def read_files(texts: Mapping[str, str] | None = None) -> tuple[ReferenceData, str]:
    """Parse and validate the four files; return the bundle and the SHA-256 of their bytes.

    `texts` (file name -> YAML text) replaces the packaged files, for tests.
    """
    if texts is None:
        pkg = resources.files("dollarguru.refdata")
        texts = {name: (pkg / name).read_text(encoding="utf-8") for name in FILES}
    digest = hashlib.sha256()
    parsed: dict[str, object] = {}
    for name in FILES:
        digest.update(name.encode() + b"\0" + texts[name].encode() + b"\0")
        parsed[name] = yaml.safe_load(texts[name])
    bundle = ReferenceData.build(
        CurrencyFile.model_validate(parsed["currencies.yaml"]),
        InstitutionFile.model_validate(parsed["institutions.yaml"]),
        CategoryFile.model_validate(parsed["categories.yaml"]),
        MerchantFile.model_validate(parsed["merchants.yaml"]),
    )
    return bundle, digest.hexdigest()


def _tally(results: list[bool | None]) -> tuple[int, int]:
    return sum(1 for r in results if r is True), sum(1 for r in results if r is False)


async def load(
    store: RefdataStore, audit: AuditStore, bundle: ReferenceData, sha256: str
) -> LoadReport:
    """Upsert the bundle, archive retired categories and audit the load (system chain)."""
    for kind, wanted in bundle.all_keys().items():
        missing = await store.owned_keys(kind) - wanted
        if missing:
            raise RefdataError(
                f"{kind} keys exist in the database but not in the files: "
                f"{', '.join(sorted(missing))}. List them under `retired:` instead of deleting."
            )
    inserted: dict[str, int] = {}
    updated: dict[str, int] = {}
    inserted["currency"], updated["currency"] = _tally(
        [await store.upsert_currency(c) for c in bundle.currencies]
    )
    inserted["institution"], updated["institution"] = _tally(
        [await store.upsert_institution(i) for i in bundle.institutions]
    )
    # Parents come first in bundle.categories, so the parent trigger always finds them.
    inserted["category"], updated["category"] = _tally(
        [await store.upsert_category(c) for c in bundle.categories]
    )
    inserted["merchant"], updated["merchant"] = _tally(
        [await store.upsert_merchant(m) for m in bundle.merchants]
    )
    archived = {
        "category": sum(
            [await store.archive_category(k) for k in sorted(bundle.retired_categories)]
        )
    }
    report = LoadReport(inserted, updated, archived, sha256)
    if report.changed:
        await record(
            audit,
            AuditEntry(
                actor="system:refdata",
                action="refdata.load",
                target_kind="refdata",
                target_id=sha256,
                meta={"inserted": inserted, "updated": updated, "archived": archived},
            ),
        )
    return report
