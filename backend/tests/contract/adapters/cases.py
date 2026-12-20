"""Adapter cases for the contract suite (docs/specs/M1.1.md §3.1).

Every SourceAdapter registers a case here: an adapter instance plus the fetch contexts it can
serve without a network (recorded fixtures, never real credentials or real data). M1.2 (files)
and M1.3 (Plaid) add their cases; the tests in test_contract.py then run against them unchanged.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml

from dollarguru.contexts.connectivity.domain.adapter import FetchContext, SourceAdapter
from dollarguru.contexts.connectivity.infrastructure.fixture_adapter import (
    FixtureAdapter,
    rivera_routes,
)

RIVERA = Path(__file__).resolve().parents[4] / "seed" / "rivera_household.yaml"
AS_OF = datetime(2026, 12, 12, 14, 41, tzinfo=UTC)
HOUSEHOLD = UUID("00000000-0000-4000-8000-0000000000a1")


@dataclass(frozen=True, slots=True)
class AdapterCase:
    name: str
    make: Callable[[], SourceAdapter]  # a fresh adapter per test (adapters may hold state)
    contexts: tuple[FetchContext, ...]


def _fixture_case() -> AdapterCase:
    data: dict[str, Any] = yaml.safe_load(RIVERA.read_text(encoding="utf-8"))
    routes = rivera_routes(data, variants=(None,))
    contexts = tuple(
        FetchContext(household_id=HOUSEHOLD, connection_id=cid, credential=None, as_of=AS_OF)
        for cid in sorted(routes, key=str)
    )
    # A small page size so every connection with data spans several pages.
    return AdapterCase("fixture", lambda: FixtureAdapter(data, routes, page_size=4), contexts)


CASES = [_fixture_case()]
