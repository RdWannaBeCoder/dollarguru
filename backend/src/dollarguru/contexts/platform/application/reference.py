"""Read models for reference data the apps show (docs/specs/M0.5.md §4.7)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class CurrencyView:
    code: str
    name: str
    minor_units: int


@dataclass(frozen=True, slots=True)
class InstitutionView:
    id: UUID
    key: str
    name: str
    kind: str
    country: str
    website: str | None
    routing: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CategoryView:
    id: UUID
    key: str | None
    name: str
    group: str
    parent_id: UUID | None
    tax_hint: str | None
    system: bool
    archived: bool


class ReferenceStore(Protocol):
    async def currencies(self) -> list[CurrencyView]: ...
    async def institutions(self) -> list[InstitutionView]: ...
    async def categories(self) -> list[CategoryView]: ...
