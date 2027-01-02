"""System reference data: currencies, institutions, categories, merchants (docs/specs/M0.5.md §4.4).

The YAML files in `dollarguru/refdata/` are parsed into the models below and validated as one
bundle, so a merchant can never point at a missing category and a removed key never silently
disappears. Ids are `uuid5(REFDATA_NAMESPACE, "<kind>:<key>")`: identical on every host, so a
backup restored elsewhere, a fixture and the loader all agree on them.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from dollarguru.core.errors import DomainError

# Fixed forever: changing it would change every reference id.
REFDATA_NAMESPACE = uuid.UUID("0777c483-2733-42f0-9677-6036163a7775")

# Mirrors refdata_key_ok() in migration 0003_platform_data.
KEY_PATTERN = r"^[a-z0-9]+(_[a-z0-9]+)*(\.[a-z0-9]+(_[a-z0-9]+)*)*$"
type Key = Annotated[str, StringConstraints(pattern=KEY_PATTERN, max_length=64)]

# Mirrors institution_routing_ok() in migration 0003_platform_data. `wallet` is a per-person
# connection (ADR-022), never an institution route.
type Adapter = Literal[
    "plaid", "flinks", "snaptrade", "questrade", "wealthsimple", "financekit", "file", "email"
]
type InstitutionKind = Literal[
    "bank", "credit_union", "brokerage", "insurer", "lender", "government"
]
# The category_group enum of migration 0001_core.
type CategoryGroup = Literal[
    "income", "essential", "discretionary", "savings", "debt", "transfer", "business"
]
_TAX_HINT = re.compile(r"^CA\.(T776\.\d{4}|[a-z][a-z0-9_]*)$")


class RefdataError(DomainError):
    """The reference data files are inconsistent."""


def reference_id(kind: str, key: str) -> uuid.UUID:
    """The stable id of a reference row."""
    return uuid.uuid5(REFDATA_NAMESPACE, f"{kind}:{key}")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=False)


class Citation(_Strict):
    url: Annotated[str, StringConstraints(pattern=r"^https://")]
    title: str
    retrieved: date


class CurrencySeed(_Strict):
    code: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
    name: Annotated[str, StringConstraints(min_length=1)]
    minor_units: Annotated[int, Field(ge=0, le=4)]


class CurrencyFile(_Strict):
    source: Citation
    currencies: tuple[CurrencySeed, ...]


class InstitutionSeed(_Strict):
    key: Key
    name: Annotated[str, StringConstraints(min_length=1)]
    kind: InstitutionKind
    country: Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")] = "CA"
    website: Annotated[str, StringConstraints(pattern=r"^https://")] | None = None
    routing: tuple[Adapter, ...]
    # `provider_ids` (adapter -> that provider's id for the bank) is the only nested entry.
    meta: Mapping[str, str | bool | dict[str, str]] = Field(
        default_factory=dict[str, str | bool | dict[str, str]]
    )

    @model_validator(mode="after")
    def _routing_unique(self) -> Self:
        if len(set(self.routing)) != len(self.routing):
            raise ValueError(f"institution {self.key}: routing lists an adapter twice")
        return self

    @model_validator(mode="after")
    def _provider_ids(self) -> Self:
        for name, value in self.meta.items():
            if isinstance(value, dict) != (name == "provider_ids"):
                raise ValueError(f"institution {self.key}: meta {name!r} has the wrong shape")
            if isinstance(value, dict) and not set(value) <= set(self.routing):
                raise ValueError(f"institution {self.key}: provider_ids names an unused adapter")
        return self

    @property
    def id(self) -> uuid.UUID:
        return reference_id("institution", self.key)


class InstitutionFile(_Strict):
    institutions: tuple[InstitutionSeed, ...]
    retired: tuple[Key, ...] = ()


class CategoryNode(_Strict):
    key: Key
    name: Annotated[str, StringConstraints(min_length=1)]
    grp: CategoryGroup | None = None
    tax_hint: str | None = None
    children: tuple[CategoryNode, ...] = ()

    @model_validator(mode="after")
    def _hint(self) -> Self:
        if self.tax_hint is not None and not _TAX_HINT.fullmatch(self.tax_hint):
            raise ValueError(f"category {self.key}: tax_hint {self.tax_hint!r} is not CA.<item>")
        return self


class CategoryFile(_Strict):
    t776_source: Citation
    categories: tuple[CategoryNode, ...]
    retired: tuple[Key, ...] = ()


@dataclass(frozen=True, slots=True)
class CategoryRow:
    """One flattened category, parents before children."""

    key: str
    name: str
    grp: CategoryGroup
    tax_hint: str | None
    parent_key: str | None

    @property
    def id(self) -> uuid.UUID:
        return reference_id("category", self.key)

    @property
    def parent_id(self) -> uuid.UUID | None:
        return None if self.parent_key is None else reference_id("category", self.parent_key)


class MerchantSeed(_Strict):
    key: Key
    name: Annotated[str, StringConstraints(min_length=1)]
    aliases: tuple[Annotated[str, StringConstraints(min_length=2)], ...]
    category: Key | None
    mcc: Annotated[str, StringConstraints(pattern=r"^\d{4}$")] | None = None
    subscription: bool = False
    country: Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")] | None = "CA"

    @model_validator(mode="after")
    def _aliases(self) -> Self:
        for alias in self.aliases:
            if alias != alias.strip() or alias != alias.upper():
                raise ValueError(f"merchant {self.key}: alias {alias!r} must be trimmed upper case")
        return self

    @property
    def id(self) -> uuid.UUID:
        return reference_id("merchant", self.key)


class MerchantFile(_Strict):
    merchants: tuple[MerchantSeed, ...]
    retired: tuple[Key, ...] = ()


def flatten_categories(nodes: Sequence[CategoryNode]) -> list[CategoryRow]:
    """Depth-first, parents first; a child without `grp` inherits its parent's."""

    def walk(node: CategoryNode, parent: CategoryRow | None) -> Iterator[CategoryRow]:
        grp = node.grp or (parent.grp if parent else None)
        if grp is None:
            raise RefdataError(f"top-level category {node.key} needs a grp")
        row = CategoryRow(node.key, node.name, grp, node.tax_hint, parent.key if parent else None)
        yield row
        for child in node.children:
            yield from walk(child, row)

    return [row for node in nodes for row in walk(node, None)]


def _unique(kind: str, keys: Sequence[str]) -> None:
    seen: set[str] = set()
    dupes = sorted({k for k in keys if k in seen or seen.add(k)})
    if dupes:
        raise RefdataError(f"duplicate {kind} keys: {', '.join(dupes)}")


@dataclass(frozen=True, slots=True)
class ReferenceData:
    """A validated bundle, ready to load."""

    currencies: tuple[CurrencySeed, ...]
    institutions: tuple[InstitutionSeed, ...]
    categories: tuple[CategoryRow, ...]
    merchants: tuple[MerchantSeed, ...]
    retired_institutions: frozenset[str]
    retired_categories: frozenset[str]
    retired_merchants: frozenset[str]

    @classmethod
    def build(
        cls,
        currencies: CurrencyFile,
        institutions: InstitutionFile,
        categories: CategoryFile,
        merchants: MerchantFile,
    ) -> ReferenceData:
        rows = flatten_categories(categories.categories)
        _unique("currency", [c.code for c in currencies.currencies])
        _unique("institution", [i.key for i in institutions.institutions])
        _unique("category", [r.key for r in rows])
        _unique("merchant", [m.key for m in merchants.merchants])
        _unique("merchant alias", [a for m in merchants.merchants for a in m.aliases])
        if "CAD" not in {c.code for c in currencies.currencies}:
            raise RefdataError("CAD must be a system currency")

        cat_keys = {r.key for r in rows}
        for m in merchants.merchants:
            if m.category is not None and m.category not in cat_keys:
                raise RefdataError(f"merchant {m.key}: unknown category {m.category}")
        for kind, live, retired in (
            ("institution", {i.key for i in institutions.institutions}, institutions.retired),
            ("category", cat_keys, categories.retired),
            ("merchant", {m.key for m in merchants.merchants}, merchants.retired),
        ):
            both = live & set(retired)
            if both:
                raise RefdataError(f"{kind} keys both live and retired: {', '.join(sorted(both))}")
        return cls(
            currencies=currencies.currencies,
            institutions=institutions.institutions,
            categories=tuple(rows),
            merchants=merchants.merchants,
            retired_institutions=frozenset(institutions.retired),
            retired_categories=frozenset(categories.retired),
            retired_merchants=frozenset(merchants.retired),
        )

    def all_keys(self) -> dict[str, frozenset[str]]:
        """Every key the loader must find in the database afterwards, live or retired."""
        return {
            "institution": frozenset(i.key for i in self.institutions) | self.retired_institutions,
            "category": frozenset(r.key for r in self.categories) | self.retired_categories,
            "merchant": frozenset(m.key for m in self.merchants) | self.retired_merchants,
        }


@dataclass(frozen=True, slots=True)
class LoadReport:
    """What a load changed (inserted or updated rows), per table."""

    inserted: Mapping[str, int]
    updated: Mapping[str, int]
    archived: Mapping[str, int]
    content_hash: str

    @property
    def changed(self) -> bool:
        return (
            any(self.inserted.values()) or any(self.updated.values()) or any(self.archived.values())
        )
