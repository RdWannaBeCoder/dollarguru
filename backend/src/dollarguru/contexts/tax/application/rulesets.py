"""Load, activate and read rulesets (docs/specs/M0.5.md §4.6, ADR-011).

`load_packaged` stores each folder under `dollarguru/rulesets/<jur>/<year>/` as a
`rule_set_version` row when its content hash is new; rows are never edited. A version becomes
the one engines get only after `activate` (run once its golden tests pass). Engines receive the
typed `CaRuleSet` as an argument; they never read files or the database themselves.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from importlib import resources
from importlib.resources.abc import Traversable
from typing import Protocol

import yaml

from dollarguru.contexts.tax.domain.ruleset import (
    CaRuleSet,
    Json,
    ParsedRuleset,
    RulesetError,
    parse_ruleset,
)


@dataclass(frozen=True, slots=True)
class StoredRuleset:
    jurisdiction: str
    tax_year: int
    version: str
    content_hash: str
    content: Mapping[str, Json]
    active: bool


class RulesetStore(Protocol):
    async def find(
        self, jurisdiction: str, tax_year: int, version: str
    ) -> StoredRuleset | None: ...
    async def insert(self, parsed: ParsedRuleset) -> None: ...
    async def activate(self, jurisdiction: str, tax_year: int, version: str) -> bool: ...
    async def active(self, jurisdiction: str, tax_year: int) -> StoredRuleset | None: ...


def _folders(root: Traversable) -> list[Traversable]:
    out: list[Traversable] = []
    for jur in sorted(root.iterdir(), key=lambda t: t.name):
        if jur.is_dir() and not jur.name.startswith(("_", ".")):
            out.extend(y for y in sorted(jur.iterdir(), key=lambda t: t.name) if y.is_dir())
    return out


def read_folder(folder: Traversable) -> ParsedRuleset:
    files: dict[str, object] = {}
    for f in sorted(folder.iterdir(), key=lambda t: t.name):
        if f.name.endswith(".yaml"):
            files[f.name.removesuffix(".yaml")] = yaml.safe_load(f.read_text(encoding="utf-8"))
    return parse_ruleset(files)


def read_packaged() -> list[ParsedRuleset]:
    """Every ruleset folder shipped in the package, validated."""
    return [read_folder(f) for f in _folders(resources.files("dollarguru.rulesets"))]


async def load(store: RulesetStore, rulesets: list[ParsedRuleset]) -> list[str]:
    """Insert new versions; return 'CA 2026 2026.1' labels of those inserted.

    The same version with different content is refused: change the files, bump the version.
    """
    inserted: list[str] = []
    for r in rulesets:
        m = r.meta
        found = await store.find(m.jurisdiction, m.tax_year, m.version)
        if found is not None:
            if found.content_hash != r.content_hash:
                raise RulesetError(
                    f"{m.jurisdiction} {m.tax_year} version {m.version} is already stored with "
                    "different content; bump `version` in meta.yaml"
                )
            continue
        await store.insert(r)
        inserted.append(f"{m.jurisdiction} {m.tax_year} {m.version}")
    return inserted


async def activate(store: RulesetStore, jurisdiction: str, tax_year: int, version: str) -> None:
    if not await store.activate(jurisdiction, tax_year, version):
        raise RulesetError(f"no stored ruleset {jurisdiction} {tax_year} {version}")


async def active_ca(store: RulesetStore, tax_year: int) -> CaRuleSet:
    """The active Canada ruleset for a tax year."""
    stored = await store.active("CA", tax_year)
    if stored is None:
        raise RulesetError(f"no active CA ruleset for {tax_year}")
    return CaRuleSet.from_content(
        stored.tax_year, stored.version, stored.content_hash, stored.content
    )
