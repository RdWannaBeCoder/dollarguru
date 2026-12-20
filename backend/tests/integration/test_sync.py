"""GET /v1/sync and its change log (docs/specs/M0.7.md §3, §7)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import errors

from dollarguru.contexts.platform.domain.sync import ENTITIES, SCHEMA_1_ENTITIES, SYNC_SCHEMA
from dollarguru.core.ids import HouseholdId, UserId
from dollarguru.db.settings import DatabaseSettings
from dollarguru.db.web import Principal, current_principal
from dollarguru.entrypoints.api import create_app
from support.db import Households, Urls, scoped


def _client(urls: Urls, household: uuid.UUID) -> TestClient:
    app = create_app(DatabaseSettings(app_url=urls.app))
    app.dependency_overrides[current_principal] = lambda: Principal(
        UserId(uuid.uuid4()), HouseholdId(household)
    )
    return TestClient(app)


@pytest.fixture
def api(urls: Urls, households: Households) -> Iterator[TestClient]:
    with _client(urls, households.a) as c:
        yield c


@pytest.fixture
def api_b(urls: Urls, households: Households) -> Iterator[TestClient]:
    with _client(urls, households.b) as c:
        yield c


def _drain(
    api: TestClient, cursor: str | None = None, limit: int = 500, schema: int = SYNC_SCHEMA
) -> tuple[dict[str, Any], str]:
    """Follow has_more to the end; return merged changes/deletes and the final cursor."""
    merged: dict[str, Any] = {"changes": {}, "deletes": {}}
    while True:
        params: dict[str, Any] = {"limit": limit, "schema": schema}
        if cursor is not None:
            params["since"] = cursor
        r = api.get("/v1/sync", params=params)
        assert r.status_code == 200, r.text
        body = r.json()
        for part in ("changes", "deletes"):
            for entity, rows in body[part].items():
                if not rows:
                    continue
                merged[part].setdefault(entity, []).extend(rows)
        cursor = str(body["cursor"])
        if not body["has_more"]:
            return merged, cursor


def _add_person(urls: Urls, household: uuid.UUID, name: str) -> uuid.UUID:
    pid = uuid.uuid4()
    with psycopg.connect(urls.admin, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO person (id, household_id, display_name, relationship) "
            "VALUES (%s, %s, %s, 'other')",
            (pid, household, name),
        )
    return pid


def test_every_synced_entity_has_the_trigger(urls: Urls) -> None:
    with psycopg.connect(urls.admin) as conn:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT tgrelid::regclass::text FROM pg_trigger WHERE tgname = 'sync_log'"
            )
        }
    assert tables == set(ENTITIES)


def test_full_snapshot_is_scoped_and_pages_losslessly(
    api: TestClient, households: Households
) -> None:
    whole, _ = _drain(api)
    paged, _ = _drain(api, limit=7)
    assert whole == paged
    changes = whole["changes"]
    assert [h["id"] for h in changes["household"]] == [str(households.a)]
    assert {m["household_id"] for m in changes["membership"]} == {str(households.a)}
    assert any(c["code"] == "CAD" and c["minor_units"] == 2 for c in changes["currency"])
    assert any(c["system"] for c in changes["category"])
    assert changes["person"], "Rivera persons are synced"


def test_incremental_upsert_update_delete_and_isolation(
    api: TestClient, api_b: TestClient, urls: Urls, households: Households
) -> None:
    _, cursor = _drain(api)
    _, cursor_b = _drain(api_b)
    pid = _add_person(urls, households.a, "Sync Test")
    body, cursor = _drain(api, cursor)
    assert [p["display_name"] for p in body["changes"]["person"]] == ["Sync Test"]

    with psycopg.connect(urls.admin, autocommit=True) as conn:
        conn.execute("UPDATE person SET display_name = 'Renamed' WHERE id = %s", (pid,))
    body, cursor = _drain(api, cursor)
    assert [p["display_name"] for p in body["changes"]["person"]] == ["Renamed"]

    with psycopg.connect(urls.admin, autocommit=True) as conn:
        conn.execute("DELETE FROM person WHERE id = %s", (pid,))
    body, cursor = _drain(api, cursor)
    assert [{k: v for k, v in d.items() if v is not None} for d in body["deletes"]["person"]] == [
        {"id": str(pid)}
    ]
    assert "person" not in body["changes"]

    # Household B saw none of it.
    body_b, _ = _drain(api_b, cursor_b)
    assert "person" not in body_b["changes"]
    assert "person" not in body_b["deletes"]

    # Nothing new: an empty page that keeps working.
    body, _ = _drain(api, cursor)
    assert body == {"changes": {}, "deletes": {}}


def test_reference_changes_reach_every_household(
    api: TestClient, api_b: TestClient, urls: Urls
) -> None:
    _, ca = _drain(api)
    _, cb = _drain(api_b)
    with psycopg.connect(urls.fx, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO fx_rate (base, quote, as_of, rate, source, source_ref) VALUES "
            "('USD','CAD','2026-12-12',1.3725,'boc_valet','boc_valet:FXUSDCAD') "
            "ON CONFLICT DO NOTHING"
        )
    for client, cursor in ((api, ca), (api_b, cb)):
        body, _ = _drain(client, cursor)
        rates = body["changes"]["fx_rate"]
        assert {"base": "USD", "as_of": "2026-12-12", "rate": "1.3725000000"}.items() <= rates[
            0
        ].items()


def test_out_of_order_commits_are_never_skipped(
    api: TestClient, urls: Urls, households: Households
) -> None:
    """T1 starts first and commits last; a sync between the two commits must not move the
    cursor past T1 (the bug a plain sequence cursor has)."""
    _, cursor = _drain(api)
    slow = psycopg.connect(urls.admin)
    try:
        slow_id = uuid.uuid4()
        slow.execute(
            "INSERT INTO person (id, household_id, display_name, relationship) "
            "VALUES (%s, %s, 'Slow', 'other')",
            (slow_id, households.a),
        )  # T1 holds its xid, uncommitted
        _add_person(urls, households.a, "Fast")  # T2 commits first
        body, cursor = _drain(api, cursor)
        # T2's change sits above T1's xid, so it waits for T1: nothing is lost by waiting.
        assert "person" not in body["changes"]
        slow.commit()
    finally:
        slow.close()
    body, cursor = _drain(api, cursor)
    names = {p["display_name"] for p in body["changes"]["person"]}
    assert names == {"Slow", "Fast"}
    with psycopg.connect(urls.admin, autocommit=True) as conn:
        conn.execute("DELETE FROM person WHERE display_name IN ('Slow', 'Fast')")


def test_bad_and_stale_cursors(api: TestClient, urls: Urls) -> None:
    assert api.get("/v1/sync", params={"since": "not-a-cursor"}).status_code == 400
    _, cursor = _drain(api)
    with psycopg.connect(urls.owner, autocommit=True) as conn:
        conn.execute("SELECT sync_rotate_epoch()")  # what a restore in place does
    r = api.get("/v1/sync", params={"since": cursor, "schema": SYNC_SCHEMA})
    assert r.status_code == 410
    assert r.json()["code"] == "sync_reset_required"
    _drain(api)  # a fresh snapshot works


def test_change_log_isolation_and_append_only(urls: Urls, households: Households) -> None:
    _add_person(urls, households.b, "Only B")
    with scoped(urls.app, households.a) as conn:
        seen = {r[0] for r in conn.execute("SELECT DISTINCT household_id FROM sync_change")}
        assert seen <= {households.a, None}
    with scoped(urls.app, households.b) as conn:
        assert conn.execute(
            "SELECT count(*) FROM sync_change WHERE household_id = %s", (households.b,)
        ).fetchone() != (0,)
    for sql in (
        "INSERT INTO sync_change (entity, entity_key) VALUES ('person', '{}')",
        "UPDATE sync_change SET entity = 'x'",
        "DELETE FROM sync_change",
        "UPDATE sync_epoch SET epoch = gen_random_uuid()",
    ):
        with pytest.raises(errors.InsufficientPrivilege), scoped(urls.app, households.a) as conn:
            conn.execute(sql)  # type: ignore[arg-type] - literal test SQL
    with psycopg.connect(urls.admin, autocommit=True) as conn:
        conn.execute("DELETE FROM person WHERE display_name = 'Only B'")


def test_older_app_builds_get_only_their_schema(api: TestClient) -> None:
    """An installed build decodes schema 1; it must never see a key added later (M1.1)."""
    r = api.get("/v1/sync", params={"limit": 1000})
    assert r.status_code == 200
    body = r.json()
    assert body["schema_version"] == 1
    assert set(body["changes"]) == set(SCHEMA_1_ENTITIES)
    assert set(body["deletes"]) == set(SCHEMA_1_ENTITIES)
    old_cursor = body["cursor"]
    new = api.get("/v1/sync", params={"limit": 1000, "schema": 2}).json()
    assert set(new["changes"]) == set(ENTITIES)
    # A cursor is bound to its schema: upgrading the app means one resync.
    r = api.get("/v1/sync", params={"since": old_cursor, "schema": 2})
    assert r.status_code == 410
    _, cursor = _drain(api, schema=1)
    assert api.get("/v1/sync", params={"since": cursor}).status_code == 200
    assert api.get("/v1/sync", params={"schema": 3}).status_code == 422
