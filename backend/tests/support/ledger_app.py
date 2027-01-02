"""A signed-in member working on the Rivera ledger over HTTP, with the classifier run by hand."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import yaml
from fastapi.testclient import TestClient

from dollarguru.contexts.ledger.application.classification import ClassifyReport, classify
from dollarguru.contexts.ledger.infrastructure.classify_store import SqlClassifyStore
from dollarguru.core.ids import HouseholdId, UserId
from dollarguru.db.engine import make_engine, make_session_factory
from dollarguru.db.session import job_scope
from dollarguru.db.settings import DatabaseSettings
from dollarguru.db.web import Principal, current_principal
from dollarguru.entrypoints.api import create_app
from dollarguru.entrypoints.ledger import ALL_DAYS
from support.db import Households, Urls

DATA: dict[str, Any] = yaml.safe_load(
    (Path(__file__).resolve().parents[3] / "seed" / "rivera_household.yaml").read_text()
)
NS = uuid.UUID(DATA["meta"]["id_namespace"])
NOW = datetime(2026, 12, 12, 14, 41, tzinfo=UTC)

_CLEAN = (
    "DELETE FROM transfer_link WHERE household_id = %s",
    "DELETE FROM txn_annotation WHERE household_id = %s",
    "DELETE FROM ledger_edit WHERE household_id = %s AND undoes IS NOT NULL",
    "DELETE FROM ledger_edit WHERE household_id = %s",
    "DELETE FROM txn_enrichment WHERE household_id = %s",
    "DELETE FROM rule WHERE household_id = %s",
    "DELETE FROM category_suggestion WHERE household_id = %s",
    "DELETE FROM llm_usage WHERE purpose = 'categorization' AND household_id = %s",
    "DELETE FROM consent WHERE kind = 'llm_categorization' AND household_id = %s",
    "UPDATE account SET ai_excluded = false WHERE household_id = %s",
    "DELETE FROM txn WHERE description_raw LIKE 'TEST %%' AND household_id = %s",
    "DELETE FROM category WHERE parent_id IS NOT NULL AND household_id = %s",
    "DELETE FROM category WHERE household_id = %s",
    "DELETE FROM outbox_event WHERE household_id = %s",
    "DELETE FROM procrastinate_jobs WHERE task_name LIKE 'ledger:%%' "
    "AND args->>'household_id' = %s::text",
)


def uid(kind: str, key: str) -> uuid.UUID:
    return uuid.uuid5(NS, f"{kind}:{key}")


def txn(key: str) -> str:
    return str(uid("txn", key))


@dataclass
class Ledger:
    urls: Urls
    hh: Households
    client: TestClient

    # ------------------------------------------------------------------------------ database

    def q(self, sql: str, params: tuple[object, ...] = ()) -> list[tuple[Any, ...]]:
        with psycopg.connect(self.urls.admin) as c:
            cur = c.execute(sql, params)  # type: ignore[arg-type]
            return list(cur.fetchall()) if cur.description else []

    def reset(self) -> None:
        with psycopg.connect(self.urls.admin) as c, c.transaction():
            for sql in _CLEAN:
                c.execute(sql, (self.hh.a,))

    def classify(self, household: uuid.UUID | None = None) -> ClassifyReport:
        async def go() -> ClassifyReport:
            engine = make_engine(self.urls.app, pool_size=1)
            try:
                scope = HouseholdId(household or self.hh.a)
                async with job_scope(make_session_factory(engine), scope) as session:
                    return await classify(SqlClassifyStore(session), ALL_DAYS, now=NOW)
            finally:
                await engine.dispose()

        return asyncio.run(go())

    def category(self, key: str) -> str:
        [(found,)] = self.q(
            "SELECT id FROM category WHERE key = %s AND household_id IS NULL", (key,)
        )
        return str(found)

    def private_account(self, name: str) -> uuid.UUID:
        """One that only the signed-in person sees."""
        spec = {"name": name, "kind": "cash", "currency": "CAD", "visibility": "private"}
        return uuid.UUID(self.post("/v1/accounts", spec, 201)["id"])

    def add_row(self, account: str | uuid.UUID, amount: int, day: date | None, wording: str) -> str:
        """A synced bank row; TEST rows are removed by `reset`."""
        ident = uuid.uuid4()
        where = account if isinstance(account, uuid.UUID) else uid("account", account)
        self.q(
            "INSERT INTO txn (id, household_id, account_id, posted_on, amount_minor, currency, "
            "description_raw, dedupe_key, source, source_ref, observed_at) VALUES "
            "(%s, %s, %s, %s, %s, 'CAD', %s, %s, 'plaid', %s, now())",
            (ident, self.hh.a, where, day, amount, f"TEST {wording}",
             str(ident), str(ident)),
        )  # fmt: skip
        return str(ident)

    def queued(self, task: str = "ledger:classify") -> int:
        [(n,)] = self.q(
            "SELECT count(*) FROM procrastinate_jobs WHERE task_name = %s AND status = 'todo' "
            "AND args->>'household_id' = %s",
            (task, str(self.hh.a)),
        )
        return int(n)

    def events(self) -> list[dict[str, Any]]:
        return [
            r[0]
            for r in self.q(
                "SELECT payload FROM outbox_event WHERE household_id = %s "
                "AND type = 'ledger.transactions_changed' ORDER BY id",
                (self.hh.a,),
            )
        ]

    # ---------------------------------------------------------------------------------- HTTP

    def get(self, path: str, status: int = 200, **params: Any) -> Any:
        r = self.client.get(path, params=params)
        assert r.status_code == status, r.text
        return r.json(parse_float=Decimal)

    def send(self, method: str, path: str, body: Any = None, status: int = 200) -> Any:
        r = self.client.request(method, path, json=body)
        assert r.status_code == status, r.text
        return r.json()

    def post(self, path: str, body: Any = None, status: int = 200) -> Any:
        return self.send("POST", path, body, status)

    def detail(self, txn_id: str) -> Any:
        return self.get(f"/v1/transactions/{txn_id}")

    def shown(self, txn_id: str) -> tuple[str, str, str]:
        """category key, what decided it, kind"""
        t = self.detail(txn_id)["transaction"]
        return t["category"]["key"] or t["category"]["name"], t["step"], t["kind"]

    def edit(self, txn_id: str, status: int = 200, **change: Any) -> Any:
        version = change.pop("expected_version", None)
        if version is None:
            version = self.detail(txn_id)["transaction"]["version"]
        body = {"expected_version": version, **change}
        return self.post(f"/v1/transactions/{txn_id}/edits", body, status)


@contextmanager
def ledger_app(
    urls: Urls,
    hh: Households,
    *,
    role: str = "owner",
    household: uuid.UUID | None = None,
    user: str = "alex_user",
) -> Iterator[Ledger]:
    app = create_app(DatabaseSettings(app_url=urls.app))
    app.dependency_overrides[current_principal] = lambda: Principal(
        UserId(uid("user", user)), HouseholdId(household or hh.a), role=role
    )
    with TestClient(app) as client:
        yield Ledger(urls, hh, client)
