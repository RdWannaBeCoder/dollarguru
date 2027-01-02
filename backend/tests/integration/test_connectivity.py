"""M1.1 connectivity end to end on Postgres 19 (docs/specs/M1.1.md §9).

Runs in a database of its own: the syncs write rows. Northbank's seeded transactions and
balances are removed first, so its fixture sync is the only source for them; Lakeshore keeps
its seeded rows, so its fixture sync is a second route for the same transactions (FR-007).
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest
import yaml
from alembic import command
from fastapi.testclient import TestClient

from dollarguru.contexts.connectivity.application import health, sync
from dollarguru.contexts.connectivity.infrastructure.credentials import NoCredentials
from dollarguru.contexts.connectivity.infrastructure.fixture_adapter import (
    FixtureAdapter,
    rivera_routes,
)
from dollarguru.contexts.connectivity.infrastructure.scheduler import due_connections
from dollarguru.contexts.platform.application.keys import Kek
from dollarguru.contexts.platform.infrastructure.sync_compaction import compact
from dollarguru.core.ids import HouseholdId, UserId
from dollarguru.core.secrets import SecretValue
from dollarguru.db.engine import make_engine, make_session_factory
from dollarguru.db.session import system_scope
from dollarguru.db.settings import DatabaseSettings
from dollarguru.db.web import Principal, current_principal
from dollarguru.engines.connection_health import ConnStatus, ErrorCode
from dollarguru.entrypoints import cli
from dollarguru.entrypoints.api import create_app
from dollarguru.entrypoints.connectivity import (
    RIVERA,
    SqlWorkspace,
    build_adapters,
    credential_store,
)
from support.db import Households, Urls, alembic_config
from support.privacy import open_accounts

KEK = Kek({1: bytes(range(32))})
AS_OF = datetime(2026, 12, 12, 14, 41, tzinfo=UTC)  # the seed's "now" (9:41 Toronto)
DATA: dict[str, Any] = yaml.safe_load(RIVERA.read_text())


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def now(self) -> datetime:
        return self.at

    def today(self, tz: object = None) -> Any:  # pragma: no cover - unused
        return self.at.date()


def _ns(variant: str | None) -> uuid.UUID:
    base = uuid.UUID(DATA["meta"]["id_namespace"])
    return uuid.uuid5(base, f"variant:{variant}") if variant else base


def conn_id(key: str, variant: str | None = None) -> uuid.UUID:
    return uuid.uuid5(_ns(variant), f"connection:{key}")


def acct_id(key: str, variant: str | None = None) -> uuid.UUID:
    return uuid.uuid5(_ns(variant), f"account:{key}")


@dataclass
class Env:
    urls: Urls
    hh: Households


@pytest.fixture(scope="module")
def env(
    fresh_db_factory: Callable[[], Urls], household_loader: Callable[[Urls], Households]
) -> Env:
    u = fresh_db_factory()
    command.upgrade(alembic_config(u.owner), "head")
    hh = household_loader(u)
    nb = [acct_id(k) for k in ("nb_chequing", "nb_hisa", "nb_loc")]
    with psycopg.connect(u.admin) as c, c.transaction():
        doomed = "(SELECT id FROM txn WHERE account_id = ANY(%s))"
        c.execute(
            f"DELETE FROM transfer_link WHERE out_txn_id IN {doomed} OR in_txn_id IN {doomed}",
            (nb, nb),
        )
        c.execute(f"DELETE FROM txn_split WHERE txn_id IN {doomed}", (nb,))
        c.execute("UPDATE txn SET superseded_by = NULL WHERE account_id = ANY(%s)", (nb,))
        c.execute("DELETE FROM txn WHERE account_id = ANY(%s)", (nb,))
        c.execute("DELETE FROM balance_observation WHERE account_id = ANY(%s)", (nb,))
        # populate_extras wrote placeholder data keys (not wrapped by this test's KEK).
        c.execute("DELETE FROM connection_credential")
        c.execute("DELETE FROM data_key")
    return Env(u, hh)


@dataclass
class Rig:
    ws: SqlWorkspace
    fixture: FixtureAdapter
    clock: Clock
    env: Env


@pytest.fixture
async def rig(env: Env) -> AsyncIterator[Rig]:
    engine = make_engine(env.urls.app, pool_size=2)
    clock = Clock(AS_OF)
    fixture = FixtureAdapter(DATA, rivera_routes(DATA), page_size=10)
    ws = SqlWorkspace(
        make_session_factory(engine),
        KEK,
        {"fixture": fixture, "flinks": fixture, "plaid": fixture},
        clock=clock,
        jobs=True,
    )
    yield Rig(ws, fixture, clock, env)
    await engine.dispose()


def q(env: Env, sql: str, params: tuple[object, ...] = ()) -> list[tuple[Any, ...]]:
    with psycopg.connect(env.urls.admin) as c:
        return list(c.execute(sql, params).fetchall())  # type: ignore[arg-type]


def nb_txns_in_seed() -> int:
    nb = {"nb_chequing", "nb_hisa", "nb_loc"}
    return sum(1 for t in DATA["transactions"] if t["acct"] in nb)


NB = conn_id("conn_northbank")
LAKESHORE = conn_id("conn_lakeshore")
SUMMIT = conn_id("conn_summit")
CREDS = NoCredentials()


@pytest.mark.anyio
async def test_first_sync_projects_encrypted_raw_records(rig: Rig) -> None:
    out = await sync.run_sync(rig.ws, CREDS, rig.env.hh.a, NB, "manual")
    assert out.outcome == "success", out
    assert out.status is ConnStatus.HEALTHY
    expected = nb_txns_in_seed()
    assert out.counts["txns_new"] == expected
    assert out.counts["balances_new"] == 3
    assert out.counts.get("accounts_created", 0) == 0  # seeded links are reused
    [(txns,)] = q(rig.env, "SELECT count(*) FROM txn WHERE connection_id = %s", (NB,))
    assert txns == expected
    # Raw payloads are sealed: no description text in the stored bytes.
    rows = q(
        rig.env, "SELECT payload_enc, payload_hash FROM raw_record WHERE connection_id = %s", (NB,)
    )
    assert rows
    assert all(b"CRA INSTALMENT" not in bytes(r[0]) for r in rows)
    assert all(r[1].startswith("hmac:") for r in rows)
    [(cursor, status, nxt)] = q(
        rig.env, "SELECT cursor, status::text, next_sync_at FROM connection WHERE id = %s", (NB,)
    )
    assert cursor is not None
    assert status == "healthy"
    assert AS_OF + timedelta(hours=5, minutes=29) < nxt < AS_OF + timedelta(hours=6, minutes=31)
    events = {
        r[0] for r in q(rig.env, "SELECT type FROM outbox_event WHERE aggregate_id = %s", (NB,))
    }
    assert "connectivity.sync_completed" in events


@pytest.mark.anyio
async def test_reingest_from_the_start_stores_nothing_new(rig: Rig) -> None:
    """INV-04: the same pages again add no raw record and no transaction."""
    with psycopg.connect(rig.env.urls.admin) as c:
        c.execute("UPDATE connection SET cursor = NULL WHERE id = %s", (NB,))
    before = q(
        rig.env, "SELECT id, updated_seq FROM txn WHERE connection_id = %s ORDER BY id", (NB,)
    )
    out = await sync.run_sync(rig.ws, CREDS, rig.env.hh.a, NB, "manual")
    assert out.outcome == "success"
    assert out.counts.get("raw_new", 0) == 0
    assert out.counts["raw_duplicate"] > 0
    assert out.counts.get("txns_new", 0) == 0
    after = q(
        rig.env, "SELECT id, updated_seq FROM txn WHERE connection_id = %s ORDER BY id", (NB,)
    )
    assert after == before


@pytest.mark.anyio
async def test_reprojection_is_deterministic_and_keeps_ids(rig: Rig) -> None:
    snapshot = (
        "SELECT id, account_id, amount_minor, posted_on, description_raw FROM txn "
        "WHERE connection_id = %s ORDER BY id"
    )
    before = q(rig.env, snapshot, (NB,))
    first = await sync.reproject(rig.ws, rig.env.hh.a, NB)
    second = await sync.reproject(rig.ws, rig.env.hh.a, NB)
    assert first.raw_records == second.raw_records > 0
    assert second.counts.get("txns_updated", 0) == 0
    assert q(rig.env, snapshot, (NB,)) == before


@pytest.mark.anyio
async def test_failure_mid_sync_keeps_pages_and_resumes(rig: Rig) -> None:
    rig.fixture.fail(SUMMIT, 1, ErrorCode.PROVIDER_ERROR)
    out = await sync.run_sync(rig.ws, CREDS, rig.env.hh.a, SUMMIT, "manual")
    assert (out.outcome, out.reason, out.status) == (
        "partial",
        "provider_error",
        ConnStatus.DEGRADED,
    )
    [(cursor, nxt, failures)] = q(
        rig.env,
        "SELECT cursor, next_sync_at, failure_count FROM connection WHERE id = %s",
        (SUMMIT,),
    )
    assert cursor == "10"  # one page of ten committed
    assert nxt == AS_OF + timedelta(minutes=5)  # first backoff step
    assert failures == 1
    [(raw_after_fail,)] = q(
        rig.env, "SELECT count(*) FROM raw_record WHERE connection_id = %s", (SUMMIT,)
    )
    assert raw_after_fail == 10
    rig.fixture.heal(SUMMIT)
    rig.clock.at = AS_OF + timedelta(minutes=6)
    out = await sync.run_sync(rig.ws, CREDS, rig.env.hh.a, SUMMIT, "scheduled")
    assert (out.outcome, out.status) == ("success", ConnStatus.HEALTHY)
    assert out.counts.get("raw_duplicate", 0) == 0  # resumed after page 1, nothing re-fetched
    [(total,)] = q(rig.env, "SELECT count(*) FROM raw_record WHERE connection_id = %s", (SUMMIT,))
    assert total > raw_after_fail
    # A scheduled tick before the next slot is a no-op.
    again = await sync.run_sync(rig.ws, CREDS, rig.env.hh.a, SUMMIT, "scheduled")
    assert (again.outcome, again.reason) == ("skipped", "not_due")


@pytest.mark.anyio
async def test_auth_error_needs_reauth_and_repair_keeps_accounts(rig: Rig) -> None:
    rig.fixture.fail(SUMMIT, 0, ErrorCode.AUTH_REQUIRED)
    rig.clock.at = AS_OF + timedelta(hours=7)
    accounts_before = q(
        rig.env,
        "SELECT account_id FROM provider_account_link WHERE connection_id = %s ORDER BY 1",
        (SUMMIT,),
    )
    out = await sync.run_sync(rig.ws, CREDS, rig.env.hh.a, SUMMIT, "manual")
    assert (out.outcome, out.status) == ("failed", ConnStatus.NEEDS_REAUTH)
    [(nxt,)] = q(rig.env, "SELECT next_sync_at FROM connection WHERE id = %s", (SUMMIT,))
    assert nxt is None  # waits for the user
    action, queued = await health.repair(rig.ws, rig.env.hh.a, SUMMIT, actor="user:test")
    assert action.kind.value == "relink"
    assert queued is None
    rig.fixture.heal(SUMMIT)
    out = await sync.run_sync(rig.ws, CREDS, rig.env.hh.a, SUMMIT, "repair")
    assert (out.outcome, out.status) == ("success", ConnStatus.HEALTHY)
    accounts_after = q(
        rig.env,
        "SELECT account_id FROM provider_account_link WHERE connection_id = %s ORDER BY 1",
        (SUMMIT,),
    )
    assert accounts_after == accounts_before  # FR-321: same connection, same accounts


@pytest.mark.anyio
async def test_second_route_is_held_as_possible_duplicates(rig: Rig) -> None:
    """Lakeshore's seeded rows plus a fixture sync of the same transactions (FR-007)."""
    with psycopg.connect(rig.env.urls.admin) as c:
        c.execute("UPDATE connection SET status = 'healthy' WHERE id = %s", (LAKESHORE,))
    seeded = q(
        rig.env,
        "SELECT count(*) FROM txn WHERE account_id = %s AND connection_id IS NULL "
        "AND posted_on IS NOT NULL",
        (acct_id("lc_savings"),),
    )[0][0]
    out = await sync.run_sync(rig.ws, CREDS, rig.env.hh.a, LAKESHORE, "manual")
    assert out.outcome == "success"
    assert out.counts["suspected_duplicates"] >= seeded > 0
    [(held,)] = q(
        rig.env,
        "SELECT count(*) FROM txn_duplicate_review r JOIN txn t ON t.id = r.txn_id "
        "WHERE t.connection_id = %s AND r.status = 'pending'",
        (LAKESHORE,),
    )
    assert held == out.counts["suspected_duplicates"]
    # Held rows are out of totals: txn_current keeps one copy of each.
    with psycopg.connect(rig.env.urls.admin) as c:
        c.execute("SELECT set_config('app.household_id', %s, false)", (str(rig.env.hh.a),))
        [(current,)] = c.execute(
            "SELECT count(*) FROM txn_current WHERE account_id = %s AND posted_on IS NOT NULL",
            (acct_id("lc_savings"),),
        ).fetchall()
    assert current == seeded
    # Dismissing one releases it; confirming another supersedes it.
    [(r1,), (r2,)] = q(
        rig.env,
        "SELECT r.id FROM txn_duplicate_review r JOIN txn t ON t.id = r.txn_id "
        "WHERE t.connection_id = %s ORDER BY r.id LIMIT 2",
        (LAKESHORE,),
    )
    await health.decide_duplicate(rig.ws, rig.env.hh.a, r1, confirm=False, actor="user:test")
    row = await health.decide_duplicate(rig.ws, rig.env.hh.a, r2, confirm=True, actor="user:test")
    [(superseded,)] = q(rig.env, "SELECT superseded_by FROM txn WHERE id = %s", (row.txn_id,))
    assert superseded == row.duplicate_of_txn_id
    with pytest.raises(health.ConflictError):
        await health.decide_duplicate(rig.ws, rig.env.hh.a, r2, confirm=True, actor="user:test")
    # Re-projection does not ask again about decided pairs.
    out = await sync.reproject(rig.ws, rig.env.hh.a, LAKESHORE)
    assert out.counts.get("suspected_duplicates", 0) == 0


@pytest.mark.anyio
async def test_health_center_golden_rivera(rig: Rig) -> None:
    """Mockup 19 on the untouched household B: 2 need attention, $11,520 may be out of date."""
    center = await health.health_center(rig.ws, rig.env.hh.b)
    assert center.needs_attention == 2
    assert center.at_risk.total.to_decimal() == Decimal("11520.00")
    assert set(center.at_risk.account_ids) == {
        acct_id("lc_savings", "b"),
        acct_id("maplecard_visa", "b"),
    }
    views = {v.connection.connection_id: v for v in center.connections}
    lake = views[conn_id("conn_lakeshore", "b")]
    assert lake.repair is not None
    assert lake.balance_at_risk.to_decimal() == Decimal("8400.00")
    accounts = {
        a.account.account_id: a for a in await health.accounts_overview(rig.ws, rig.env.hh.b)
    }
    assert accounts[acct_id("lc_savings", "b")].status.value == "needs_attention"
    assert accounts[acct_id("nb_chequing", "b")].status.value == "synced"
    assert accounts[acct_id("car_loan", "b")].status.value == "manual"


@pytest.mark.anyio
async def test_household_isolation_and_refresh_limit(rig: Rig) -> None:
    # Household B's workspace cannot see A's connection.
    with pytest.raises(health.NotFoundError):
        await health.request_refresh(rig.ws, rig.env.hh.b, NB, actor="user:test")
    out = await sync.run_sync(rig.ws, CREDS, rig.env.hh.b, NB, "manual")
    assert (out.outcome, out.reason) == ("skipped", "not_found")
    # FR-008: one manual refresh per 15 minutes.
    rig.clock.at = AS_OF + timedelta(days=2)
    first = await health.request_refresh(rig.ws, rig.env.hh.a, NB, actor="user:test")
    assert first.job_id is not None
    again = await health.request_refresh(
        rig.ws, rig.env.hh.a, conn_id("conn_cedar"), actor="user:test"
    )
    assert again.job_id is not None
    await sync.run_sync(rig.ws, CREDS, rig.env.hh.a, NB, "manual")
    with pytest.raises(health.RefreshTooSoonError) as err:
        await health.request_refresh(rig.ws, rig.env.hh.a, NB, actor="user:test")
    assert timedelta(0) < err.value.retry_after <= timedelta(minutes=15)


@pytest.mark.anyio
async def test_disconnect_unlinks_keeps_history_and_forgets_credential(rig: Rig, env: Env) -> None:
    cred_engine = make_engine(env.urls.cred, pool_size=1)
    try:
        creds = credential_store(make_session_factory(cred_engine), rig.ws)
        cedar = conn_id("conn_cedar")
        await creds.write(env.hh.a, cedar, SecretValue("access-sandbox-not-real"))
        [(stored,)] = q(
            env, "SELECT secret_enc FROM connection_credential WHERE connection_id = %s", (cedar,)
        )
        assert b"access-sandbox" not in bytes(stored)
        got = await creds.read(env.hh.a, cedar)
        assert got is not None
        assert got.reveal() == "access-sandbox-not-real"
        assert await creds.read(env.hh.b, cedar) is None  # RLS: B never sees A's credential
        txns_before = q(
            env, "SELECT count(*) FROM txn WHERE account_id = %s", (acct_id("cedar_home_mtg"),)
        )
        unlinked = await health.disconnect(rig.ws, env.hh.a, cedar, actor="user:test")
        assert unlinked == 2
        [(status,)] = q(env, "SELECT status::text FROM connection WHERE id = %s", (cedar,))
        assert status == "disabled"
        jobs = q(
            env,
            "SELECT args->>'connection_id' FROM procrastinate_jobs "
            "WHERE task_name = 'connectivity:forget_credential'",
        )
        assert (str(cedar),) in jobs
        assert await creds.forget(env.hh.a, cedar)
        assert await creds.read(env.hh.a, cedar) is None
        assert (
            q(env, "SELECT count(*) FROM txn WHERE account_id = %s", (acct_id("cedar_home_mtg"),))
            == txns_before
        )
        out = await sync.run_sync(rig.ws, CREDS, env.hh.a, cedar, "manual")
        assert (out.outcome, out.reason) == ("skipped", "disabled")
    finally:
        await cred_engine.dispose()


@pytest.mark.anyio
async def test_scheduler_sees_due_connections_only(env: Env) -> None:
    engine = make_engine(env.urls.sched, pool_size=1)
    try:
        async with system_scope(make_session_factory(engine)) as session:
            due = await due_connections(session, AS_OF + timedelta(days=30))
    finally:
        await engine.dispose()
    pairs = set(due)
    assert (env.hh.b, conn_id("conn_northbank", "b")) in pairs
    assert (env.hh.b, conn_id("conn_lakeshore", "b")) not in pairs  # needs_reauth waits
    assert (env.hh.a, conn_id("conn_cedar")) not in pairs  # disabled


@pytest.mark.anyio
async def test_compaction_moves_the_horizon(env: Env) -> None:
    with api(env, env.hh.b, user_id("alex_user", "b")) as c:
        before = c.get("/v1/sync", params={"limit": 1000, "schema": 2}).json()
    with psycopg.connect(env.urls.admin) as conn:  # a change after that cursor...
        conn.execute(
            "UPDATE account SET nickname = 'Compacted' WHERE id = %s", (acct_id("nb_hisa", "b"),)
        )
    engine = make_engine(env.urls.compact, pool_size=1)  # ...whose log row is compacted away
    try:
        async with system_scope(make_session_factory(engine)) as session:
            done = await compact(session, datetime.now(UTC) + timedelta(days=31))
    finally:
        await engine.dispose()
    assert done.deleted > 0
    [(left,)] = q(env, "SELECT count(*) FROM sync_change")
    assert left == 0
    [(horizon,)] = q(env, "SELECT compacted_below::text FROM sync_epoch")
    assert int(horizon) == done.horizon > 0
    with api(env, env.hh.b, user_id("alex_user", "b")) as c:
        # A cursor from before the horizon can't be continued: its log rows are gone.
        stale = c.get("/v1/sync", params={"since": before["cursor"], "schema": 2})
        assert stale.status_code == 410
        fresh = c.get("/v1/sync", params={"schema": 2, "limit": 1000})
        assert fresh.status_code == 200
        assert fresh.json()["changes"]["txn"]


def test_adapter_registry_refuses_overrides_outside_dev() -> None:
    assert set(build_adapters({"DG_ENV": "prod"})) == {"file", "plaid"}
    with pytest.raises(RuntimeError, match="only allowed"):
        build_adapters({"DG_ENV": "prod", "DG_ADAPTER_OVERRIDES": "plaid:fixture"})
    dev = build_adapters({"DG_ENV": "dev", "DG_ADAPTER_OVERRIDES": "plaid:fixture"})
    assert set(dev) == {"file", "fixture", "plaid"}
    with pytest.raises(RuntimeError, match="only ':fixture'"):
        build_adapters({"DG_ENV": "dev", "DG_ADAPTER_OVERRIDES": "plaid:real"})


# ------------------------------------------------------------------------------------ the API


def user_id(key: str, variant: str | None = None) -> uuid.UUID:
    return uuid.uuid5(_ns(variant), f"user:{key}")


@contextmanager
def api(
    env: Env, household: uuid.UUID, user: uuid.UUID, role: str = "owner"
) -> Iterator[TestClient]:
    app = create_app(DatabaseSettings(app_url=env.urls.app))
    app.dependency_overrides[current_principal] = lambda: Principal(
        UserId(user), HouseholdId(household), role=role
    )
    with TestClient(app) as client:
        app.state.connectivity = SqlWorkspace(
            app.state.session_factory, None, build_adapters({"DG_ENV": "test"}), clock=Clock(AS_OF)
        )
        yield client


def test_api_health_center_and_accounts(env: Env) -> None:
    open_accounts(env.urls, env.hh.b)
    with api(env, env.hh.b, user_id("alex_user", "b")) as c:
        r = c.get("/v1/connections")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["needs_attention"] == 2
        assert body["balance_at_risk"] == {"amount": "11520.00", "currency": "CAD"}
        lake = next(
            x for x in body["connections"] if x["id"] == str(conn_id("conn_lakeshore", "b"))
        )
        assert lake["status"] == "needs_reauth"
        assert lake["repair"]["kind"] in {"relink", "retry"}
        r = c.get("/v1/accounts")
        assert r.status_code == 200
        accounts = {a["id"]: a for a in r.json()["accounts"]}
        card = accounts[str(acct_id("maplecard_visa", "b"))]
        assert card["balance"] == {"amount": "-3120.00", "currency": "CAD"}
        assert (card["side"], card["status"]) == ("liability", "needs_attention")
        detail = c.get(f"/v1/accounts/{acct_id('nb_chequing', 'b')}")
        assert detail.status_code == 200
        assert detail.json()["routes"][0]["adapter"] == "flinks"
        assert c.get(f"/v1/accounts/{acct_id('nb_chequing')}").status_code == 404  # household A's
        conn = c.get(f"/v1/connections/{conn_id('conn_lakeshore', 'b')}")
        assert conn.status_code == 200
        assert c.get(f"/v1/connections/{NB}").status_code == 404


def test_api_transactions_page_without_overlap(env: Env) -> None:
    account = acct_id("nb_chequing", "b")
    with api(env, env.hh.b, user_id("alex_user", "b")) as c:
        seen: list[str] = []
        cursor = None
        while True:
            params: dict[str, str | int] = {"limit": 7}
            if cursor:
                params["before"] = cursor
            r = c.get(f"/v1/accounts/{account}/transactions", params=params)
            assert r.status_code == 200, r.text
            page = r.json()
            seen += [t["id"] for t in page["transactions"]]
            cursor = page["next_cursor"]
            if cursor is None:
                break
        [(total,)] = q(
            env,
            "SELECT count(*) FROM txn WHERE account_id = %s AND superseded_by IS NULL",
            (account,),
        )
        assert len(seen) == len(set(seen)) == total
        assert (
            c.get(f"/v1/accounts/{account}/transactions", params={"before": "x"}).status_code == 422
        )


def test_api_writes_are_idempotent_role_checked_and_rate_limited(env: Env) -> None:
    cedar_b = conn_id("conn_cedar", "b")
    with psycopg.connect(env.urls.admin) as conn:  # populate_extras' run is dated "now"
        conn.execute(
            "UPDATE sync_run SET started_at = %s WHERE connection_id = %s",
            (AS_OF - timedelta(days=1), cedar_b),
        )
    with api(env, env.hh.b, user_id("sam_user", "b"), role="viewer") as c:
        r = c.post(f"/v1/connections/{cedar_b}/refresh")
        assert r.status_code == 403
        assert r.json()["code"] == "permission_denied"
    with api(env, env.hh.b, user_id("alex_user", "b")) as c:
        key = {"Idempotency-Key": "refresh-cedar-0001"}
        first = c.post(f"/v1/connections/{cedar_b}/refresh", headers=key)
        assert first.status_code == 202, first.text
        assert first.json() == {"connection_id": str(cedar_b), "queued": True}
        replay = c.post(f"/v1/connections/{cedar_b}/refresh", headers=key)
        assert (replay.status_code, replay.json()) == (202, first.json())
        with psycopg.connect(env.urls.admin) as conn:
            conn.execute(
                "INSERT INTO sync_run (id, household_id, connection_id, started_at, trigger) "
                "VALUES (%s, %s, %s, %s, 'manual')",
                (uuid.uuid4(), env.hh.b, cedar_b, AS_OF - timedelta(minutes=5)),
            )
        limited = c.post(f"/v1/connections/{cedar_b}/refresh")
        assert limited.status_code == 429
        assert limited.json()["code"] == "refresh_too_soon"
        assert 0 < int(limited.headers["Retry-After"]) <= 600
        r = c.patch(f"/v1/accounts/{acct_id('nb_hisa', 'b')}", json={"nickname": "Rainy day"})
        assert r.status_code == 200, r.text
        assert r.json()["nickname"] == "Rainy day"
        bad = c.patch(f"/v1/accounts/{acct_id('nb_hisa', 'b')}", json={"kind": "spaceship"})
        assert bad.status_code == 422
        audit = q(
            env,
            "SELECT action FROM audit_log WHERE household_id = %s AND action LIKE %s",
            (env.hh.b, "connection.%"),
        )
        assert ("connection.refresh",) in audit


@pytest.mark.anyio
async def test_dev_seed_with_linked_via_adapter_syncs_back_to_the_seed(rig: Rig) -> None:
    """Q8: `make dev` loads Rivera with --linked-via-adapter and then `cli dev-sync`; the
    synced household has every seeded transaction and the seed's net worth."""
    rivera = sys.modules["check_rivera"]
    fx = rivera.Fixture(DATA, "dev")
    fx.via_adapter = True
    rivera.load_postgres(fx, rig.env.urls.owner, include_platform=False)
    hh = uuid.UUID(fx.uid("household", DATA["household"]["key"]))
    synced = [c["key"] for c in DATA["connections"] if c["adapter"] in rivera.ADAPTER_SYNCED]
    fed = fx.adapter_fed()
    assert fed
    assert q(rig.env, "SELECT count(*) FROM txn WHERE household_id = %s", (hh,))[0][0] == sum(
        t["acct"] not in fed for t in DATA["transactions"]
    )
    for key in synced:
        rig.fixture.route(conn_id(key, "dev"), key)
        out = await sync.run_sync(rig.ws, CREDS, hh, conn_id(key, "dev"), "manual")
        assert out.outcome == "success", (key, out)
    assert q(rig.env, "SELECT count(*) FROM txn WHERE household_id = %s", (hh,))[0][0] == len(
        DATA["transactions"]
    )
    net_worth = q(
        rig.env,
        "SELECT sum(current_minor) FROM (SELECT DISTINCT ON (account_id) current_minor"
        " FROM balance_observation WHERE household_id = %s ORDER BY account_id, as_of DESC) b",
        (hh,),
    )[0][0]
    assert Decimal(net_worth) / 100 == fx.net_worth()


def test_cli_reproject_queues_one_job_per_connection(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DG_DATABASE_URL", env.urls.app)
    out = cli.main(["reproject", "--household", str(env.hh.b), "--adapter", "plaid"])
    assert out == 0
    plaid = [c["key"] for c in DATA["connections"] if c["adapter"] == "plaid"]
    jobs = q(
        env,
        "SELECT args->>'connection_id' FROM procrastinate_jobs"
        " WHERE task_name = 'connectivity:reproject' AND args->>'household_id' = %s",
        (str(env.hh.b),),
    )
    assert sorted(j[0] for j in jobs) == sorted(str(conn_id(k, "b")) for k in plaid)
    # A second request while they wait is a no-op, not an error.
    assert cli.main(["reproject", "--household", str(env.hh.b), "--adapter", "plaid"]) == 0
    assert len(
        q(
            env,
            "SELECT 1 FROM procrastinate_jobs WHERE task_name = 'connectivity:reproject'"
            " AND args->>'household_id' = %s",
            (str(env.hh.b),),
        )
    ) == len(plaid)
