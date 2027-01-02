"""Search stays quick on a long history (docs/specs/M1.8.md §9): 20,000 rows, under a second, with
accounts of Sam's that the person asking can't see (M1.12 §10).

Review gets longer, as here it holds all 20,000 at once. Classification runs in the worker and has
no such limit.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from alembic import command

from support.db import Households, Urls, alembic_config
from support.ledger_app import Ledger, ledger_app, txn, uid

ROWS = 20_000
LIMIT_SECONDS = 1.0
REVIEW_SECONDS = 4.0


@pytest.fixture(scope="module")
def led(
    fresh_db_factory: Callable[[], Urls], household_loader: Callable[[Urls], Households]
) -> Iterator[Ledger]:
    urls = fresh_db_factory()
    command.upgrade(alembic_config(urls.owner), "head")
    with ledger_app(urls, household_loader(urls)) as made:
        made.reset()
        made.q(
            "INSERT INTO txn (id, household_id, account_id, posted_on, amount_minor, currency, "
            "description_raw, dedupe_key, source, source_ref, observed_at) "
            "SELECT uuidv7(), %s, %s, DATE '2026-11-30' - (n / 12), -(n %% 9000) - 100, 'CAD', "
            "'SHOP ' || chr(65 + n %% 26) || chr(65 + (n / 26) %% 26) || 'QX', 'speed-' || n, "
            "'plaid', 'speed-' || n, now() FROM generate_series(1, %s) AS n",
            (made.hh.a, uid("account", "maplecard_visa"), ROWS),
        )
        made.classify()
        made.q("ANALYZE")
        yield made


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("/v1/transactions", {}),
        ("/v1/transactions", {"q": "lakeside"}),
        ("/v1/transactions", {"q": "nothing at all like this"}),
        ("/v1/transactions", {"view": "review"}),
        ("/v1/transactions", {"view": "transfers"}),
        ("/v1/transactions", {"amount_min": "89.99", "direction": "out"}),
        ("/v1/transactions", {"tag": "none"}),
        ("/v1/budget-suggestions", {}),
        ("/v1/edits", {}),
        ("/v1/rules", {}),
        ("/v1/transactions", {"before": f"2023-01-01~{uid('txn', 'x')}"}),
        ("/v1/merchants", {"q": "shop"}),
        ("/v1/review", {}),
        (f"/v1/transactions/{txn('t0302_lodge')}", {}),
    ],
)
def test_under_a_second(led: Ledger, path: str, params: dict[str, Any]) -> None:
    assert led.q("SELECT 1 FROM account WHERE visibility = 'private'")
    led.get(path, **params)  # the first call also opens a connection
    start = time.perf_counter()
    led.get(path, **params)
    took = time.perf_counter() - start
    assert took < (REVIEW_SECONDS if path == "/v1/review" else LIMIT_SECONDS)


def test_the_travel_category_over_everything(led: Ledger) -> None:
    travel = led.category("travel")
    start = time.perf_counter()
    assert led.get("/v1/transactions", category_id=travel)["transactions"]
    assert time.perf_counter() - start < LIMIT_SECONDS
