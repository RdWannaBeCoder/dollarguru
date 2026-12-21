"""The contract every SourceAdapter must pass (docs/specs/M1.1.md §3.1).

- fetch is resumable from any page's cursor and the pages after it are the same items;
- re-fetching from the start gives the same raw keys and payloads (ingest stores nothing new);
- project is pure and deterministic, and every fact refers to an account the adapter reported;
- facts use Money in the account's currency, never floats;
- no payload value reaches a log record or an AdapterError detail.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import fields

import pytest

from contract.adapters.cases import AdapterCase
from dollarguru.contexts.connectivity.domain.adapter import (
    MAX_ERROR_DETAIL,
    RAW_KINDS,
    AdapterError,
    BalanceFact,
    FetchContext,
    FetchPage,
    RawItem,
    RepairAction,
    SourceAdapter,
    TxnFact,
    TxnRemoval,
)
from dollarguru.core.money import Money
from dollarguru.engines.connection_health import ErrorCode

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _pages(adapter: SourceAdapter, ctx: FetchContext, cursor: str | None) -> list[FetchPage]:
    return [page async for page in adapter.fetch(ctx, cursor)]


def _key(item: RawItem) -> tuple[str, str]:
    return item.kind, item.external_id


def _canon(item: RawItem) -> str:
    return json.dumps(
        {"k": item.kind, "e": item.external_id, "p": item.payload, "o": item.observed_at},
        sort_keys=True,
        default=str,
    )


def _items(pages: Sequence[FetchPage]) -> list[RawItem]:
    return [i for p in pages for i in p.items]


async def test_declares_its_identity(case: AdapterCase) -> None:
    adapter = case.make()
    assert adapter.kind
    assert adapter.version
    assert adapter.capabilities
    # A file connection has no refresh to rate-limit; every network adapter has one.
    assert adapter.min_refresh.total_seconds() > 0 or adapter.kind == "file"
    for code in [None, *ErrorCode]:
        action = adapter.repair(code)
        assert isinstance(action, RepairAction)
        assert action.reason


async def test_fetch_is_resumable_from_every_cursor(case: AdapterCase) -> None:
    adapter = case.make()
    multi_page = 0
    for ctx in case.contexts:
        pages = await _pages(adapter, ctx, None)
        assert pages, "a fetch yields at least one page, so the run commits its cursor"
        full = [_canon(i) for i in _items(pages)]
        multi_page += len(pages) > 1
        for n, page in enumerate(pages):
            assert page.cursor is not None
            rest = await _pages(adapter, ctx, page.cursor)
            seen = [_canon(i) for p in pages[: n + 1] for i in p.items]
            assert seen + [_canon(i) for i in _items(rest)] == full
    assert multi_page, "the case must include a connection that spans several pages"


async def test_refetch_from_start_has_the_same_keys_and_payloads(case: AdapterCase) -> None:
    adapter = case.make()
    for ctx in case.contexts:
        first = _items(await _pages(adapter, ctx, None))
        second = _items(await _pages(case.make(), ctx, None))
        assert [_canon(i) for i in first] == [_canon(i) for i in second]
        # A provider may send a record again with new content (Plaid's `modified` and
        # `removed`): raw_record keeps each version, unique by key *and* payload (M1.3).
        versions = [(_key(i), json.dumps(i.payload, sort_keys=True, default=str)) for i in first]
        assert len(versions) == len(set(versions)), "raw versions are unique per connection"
        assert all(i.kind in RAW_KINDS for i in first)
        assert all(i.observed_at.tzinfo is not None for i in first)


async def test_project_is_pure_and_well_formed(case: AdapterCase) -> None:
    adapter = case.make()
    facts_seen = 0
    for ctx in case.contexts:
        pages = await _pages(adapter, ctx, None)
        accounts = {a.external_account_id: a for p in pages for a in p.accounts}
        for a in accounts.values():
            assert a.mask is None or len(a.mask) <= 4, "only the last digits of an account"
        for item in _items(pages):
            once, twice = adapter.project(item), case.make().project(item)
            assert repr(once) == repr(twice)
            for fact in once:
                facts_seen += 1
                account = accounts[fact.external_account_id]
                for f in fields(fact):
                    assert not isinstance(getattr(fact, f.name), float), f.name
                if isinstance(fact, TxnRemoval):
                    assert fact.external_id
                elif isinstance(fact, TxnFact):
                    assert fact.external_id
                    assert fact.amount.currency.code == account.currency
                    assert fact.certainty is not None
                else:
                    assert isinstance(fact, BalanceFact)
                    assert isinstance(fact.current, Money)
                    assert fact.as_of.tzinfo is not None
    assert facts_seen


async def test_no_payload_value_is_logged(
    case: AdapterCase, caplog: pytest.LogCaptureFixture
) -> None:
    adapter = case.make()
    caplog.set_level(logging.DEBUG)
    secrets: set[str] = set()
    for ctx in case.contexts:
        for item in _items(await _pages(adapter, ctx, None)):
            adapter.project(item)
            secrets |= {str(v) for v in item.payload.values() if isinstance(v, str) and len(v) > 3}
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert not [s for s in secrets if s in logged]


async def test_errors_are_normalised_and_bounded() -> None:
    err = AdapterError(ErrorCode.BAD_DATA, "x" * (MAX_ERROR_DETAIL * 2))
    assert err.code is ErrorCode.BAD_DATA
    assert len(err.detail) == MAX_ERROR_DETAIL
