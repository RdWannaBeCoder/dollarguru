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

from dollarguru.contexts.connectivity.application import imports
from dollarguru.contexts.connectivity.application.import_ports import BatchRow
from dollarguru.contexts.connectivity.domain.adapter import FetchContext, FetchPage, SourceAdapter
from dollarguru.contexts.connectivity.domain.importers import detect
from dollarguru.contexts.connectivity.infrastructure.file_adapter import FileAdapter
from dollarguru.contexts.connectivity.infrastructure.fixture_adapter import (
    FixtureAdapter,
    rivera_routes,
)
from dollarguru.contexts.connectivity.infrastructure.plaid.adapter import PlaidAdapter
from dollarguru.contexts.platform.application.keys import HouseholdCipher
from dollarguru.core.secrets import SecretValue
from support import statements as st
from support.plaid import FakePlaid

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


def _file_case() -> AdapterCase:
    """Committed imports of synthetic Rivera statements: two files on one connection (an RBC
    CSV, then the month's OFX with a closing balance), each batch one page."""
    cipher = HouseholdCipher(1, bytes(32), bytes(range(32)))
    connection = UUID("00000000-0000-4000-8000-0000000000f1")
    files = [st.rbc_csv(), st.ofx()]
    pages: list[FetchPage] = []
    for seq, data in enumerate(files, start=1):
        result = detect.parse(
            data, as_of=AS_OF.date(), options=detect.Options(), catalog=detect.Catalog()
        )
        assert result.statement is not None
        batch = BatchRow(
            batch_id=UUID(int=seq),
            status="committed",
            format=result.format,
            captured_via="upload",
            created_by="user:test",
            created_at=AS_OF,
            updated_at=AS_OF,
            connection_id=connection,
            seq=seq,
            parser=result.statement.parser,
            checks_ok=True,
            committed_at=AS_OF,
        )
        mapped = {a.key: {"external_account_id": "acct-1"} for a in result.statement.accounts}
        pages.append(imports._page(batch, result.statement, mapped, cipher))

    async def source(household_id: UUID, connection_id: UUID, after_seq: int) -> list[FetchPage]:
        del household_id, connection_id
        return [p for p in pages if int(p.cursor or 0) > after_seq]

    ctx = FetchContext(
        household_id=HOUSEHOLD, connection_id=connection, credential=None, as_of=AS_OF
    )
    return AdapterCase("file", lambda: FileAdapter(source), (ctx,))


def _plaid_case() -> AdapterCase:
    """Synthetic Plaid responses (support/plaid.py): three sync pages with a pending->posted
    pair, a modification and a removal; holdings; paged investment activity; liabilities."""
    connection = UUID("00000000-0000-4000-8000-0000000000e1")
    ctx = FetchContext(
        household_id=HOUSEHOLD,
        connection_id=connection,
        credential=SecretValue("access-sandbox-fake"),
        as_of=AS_OF,
    )
    return AdapterCase("plaid", lambda: PlaidAdapter(FakePlaid()), (ctx,))


CASES = [_fixture_case(), _file_case(), _plaid_case()]
