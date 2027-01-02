"""Migration round trip, schema snapshot, revision pin and the API skeleton."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from typing import Annotated

import psycopg
import pytest
from alembic import command
from alembic.script import ScriptDirectory
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.core.ids import HouseholdId, UserId
from dollarguru.db.schema import HEAD_REVISION
from dollarguru.db.settings import DatabaseSettings
from dollarguru.db.web import Principal, current_principal, household_session
from dollarguru.entrypoints.api import create_app
from schema_snapshot import OUTPUT, snapshot
from support.db import Households, Urls, alembic_config, new_household, one


def test_upgrade_downgrade_upgrade_round_trip(fresh_db_factory: Callable[[], Urls]) -> None:
    urls = fresh_db_factory()
    empty = snapshot(urls.owner)
    cfg = alembic_config(urls.owner)
    command.upgrade(cfg, "head")
    migrated = snapshot(urls.owner)
    command.downgrade(cfg, "base")
    assert snapshot(urls.owner) == empty
    command.upgrade(cfg, "head")
    assert snapshot(urls.owner) == migrated


def test_categorization_downgrade_drops_the_rows_the_old_schema_refuses(
    fresh_db_factory: Callable[[], Urls],
) -> None:
    """0012 down deletes under forced row-level security, which hides rows from a plain DELETE."""
    urls = fresh_db_factory()
    cfg = alembic_config(urls.owner)
    command.upgrade(cfg, "head")
    with psycopg.connect(urls.admin) as conn:
        conn.execute("INSERT INTO currency (code, name, minor_units) VALUES ('CAD', 'x', 2)")
    hh = new_household(urls.admin)
    with psycopg.connect(urls.admin) as conn:
        conn.execute(
            "INSERT INTO consent (id, household_id, kind) VALUES (%s, %s, 'llm_categorization')",
            (uuid.uuid4(), hh),
        )
        for status in ("active", "dismissed"):
            conn.execute(
                "INSERT INTO rule (id, household_id, priority, conditions, actions, origin, "
                "status) VALUES (%s, %s, 1, '{}', '{}', 'learned', %s)",
                (uuid.uuid4(), hh, status),
            )
        conn.execute(
            "INSERT INTO llm_usage (id, household_id, purpose, model, input_tokens, "
            "output_tokens, cost_micros) VALUES (%s, %s, 'categorization', 'm', 1, 1, 1)",
            (uuid.uuid4(), hh),
        )
    command.downgrade(cfg, "0011_link_diagnostics")
    with psycopg.connect(urls.admin) as conn:
        assert one(conn, "SELECT count(*) FROM rule") == 1
        assert one(conn, "SELECT count(*) FROM llm_usage") == 0
        assert one(conn, "SELECT count(*) FROM consent") == 0
        forced = conn.execute(
            "SELECT count(*) FROM pg_class WHERE relname IN ('consent', 'llm_usage', 'rule', "
            "'transfer_link') AND relforcerowsecurity"
        ).fetchone()
    assert forced == (4,)


def test_investments_downgrade_with_rows_the_old_schema_refuses(
    fresh_db_factory: Callable[[], Urls],
) -> None:
    """0014 down: one file consent may stay active, and the new finding kind goes."""
    urls = fresh_db_factory()
    cfg = alembic_config(urls.owner)
    command.upgrade(cfg, "head")
    with psycopg.connect(urls.admin) as conn:
        conn.execute("INSERT INTO currency (code, name, minor_units) VALUES ('CAD', 'x', 2)")
    hh, account = new_household(urls.admin), uuid.uuid4()
    with psycopg.connect(urls.admin) as conn:
        conn.execute("SELECT set_config('app.household_id', %s, false)", (str(hh),))
        for n in range(3):
            conn.execute(
                "INSERT INTO consent (id, household_id, kind, scope, granted_at) VALUES "
                "(gen_random_uuid(), %s, 'llm_document_extraction', %s, now())",
                (hh, f'{{"document_id": "{n}"}}'),
            )
        conn.execute(
            "INSERT INTO account (id, household_id, name, kind, currency) "
            "VALUES (%s, %s, 'x', 'investment', 'CAD')",
            (account, hh),
        )
        conn.execute(
            "INSERT INTO data_quality_finding (id, household_id, account_id, check_kind, detail, "
            "status, engine_version, inputs_hash, first_seen_at, last_seen_at) VALUES "
            "(gen_random_uuid(), %s, %s, 'unmapped_subtype', '{}', 'open', 'x', 'x', now(), now())",
            (hh, account),
        )
    command.downgrade(cfg, "0013_ledger_edits")
    with psycopg.connect(urls.admin) as conn:
        assert one(conn, "SELECT count(*) FROM consent") == 3
        assert one(conn, "SELECT count(*) FROM consent WHERE revoked_at IS NULL") == 1
        assert one(conn, "SELECT count(*) FROM data_quality_finding") == 0
        forced = "relname IN ('consent', 'data_quality_finding') AND relforcerowsecurity"
        assert one(conn, f"SELECT count(*) FROM pg_class WHERE {forced}") == 2
    command.upgrade(cfg, "head")


def test_committed_schema_snapshot_is_current(urls: Urls) -> None:
    assert OUTPUT.read_text(encoding="utf-8") == snapshot(urls.owner), (
        "docs/schema/current.sql is stale: run `make schema` against a migrated database"
    )


def test_code_expects_the_migration_head(urls: Urls) -> None:
    script = ScriptDirectory.from_config(alembic_config(urls.owner))
    assert script.get_current_head() == HEAD_REVISION


@pytest.fixture
def client(urls: Urls) -> Iterator[TestClient]:
    app = create_app(DatabaseSettings(app_url=urls.app))
    with TestClient(app) as c:
        yield c


def test_healthz(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}


def test_readyz_reports_the_schema_revision(client: TestClient) -> None:
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "schema_revision": HEAD_REVISION}


def test_readyz_fails_when_the_database_is_unreachable() -> None:
    app = create_app(DatabaseSettings(app_url="postgresql://nobody:x@127.0.0.1:1/none"))
    with TestClient(app) as c:
        assert c.get("/readyz").status_code == 503


def _app_with_household_route(urls: Urls) -> TestClient:
    app = create_app(DatabaseSettings(app_url=urls.app))

    @app.get("/test/accounts")
    async def accounts(session: Annotated[AsyncSession, Depends(household_session)]) -> int:
        return int((await session.execute(text("SELECT count(*) FROM account"))).scalar_one())

    return TestClient(app)


def test_household_routes_answer_401_without_credentials(urls: Urls) -> None:
    with _app_with_household_route(urls) as c:
        assert c.get("/test/accounts").status_code == 401


def test_household_session_sees_only_the_principal_household(
    urls: Urls, households: Households
) -> None:
    client = _app_with_household_route(urls)
    counts = {}
    for name, hh in (("a", households.a), ("other", uuid.uuid4())):
        client.app.dependency_overrides[current_principal] = (  # type: ignore[attr-defined]
            lambda hh=hh: Principal(UserId(uuid.uuid4()), HouseholdId(hh))
        )
        with client as c:
            counts[name] = c.get("/test/accounts").json()
    assert counts["a"] > 0
    assert counts["other"] == 0
