"""Migration round trip, schema snapshot, revision pin and the API skeleton."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from typing import Annotated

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
from support.db import Households, Urls, alembic_config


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


def test_household_routes_answer_401_until_sign_in_exists(urls: Urls) -> None:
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
