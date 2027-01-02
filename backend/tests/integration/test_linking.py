"""M1.3 Plaid linking end to end on Postgres 19 (docs/specs/M1.3.md §9).

The API runs with no key-encryption key and no Plaid secret, as in production; worker steps run
with both, on their own engine, against the fake Plaid in tests/support/plaid.py.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from alembic import command
from fastapi.testclient import TestClient

from dollarguru.contexts.connectivity.application import linking, sync
from dollarguru.contexts.connectivity.infrastructure.plaid.gateway import PlaidTransportError
from dollarguru.contexts.connectivity.infrastructure.plaid.linker import PlaidLinker
from dollarguru.contexts.platform.application.keys import IntakeOpener, Kek
from dollarguru.core.ids import HouseholdId, UserId
from dollarguru.db.engine import make_engine, make_session_factory
from dollarguru.db.settings import DatabaseSettings
from dollarguru.db.web import Principal, current_principal
from dollarguru.entrypoints.api import create_app
from dollarguru.entrypoints.connectivity import (
    SqlWorkspace,
    build_adapters,
    credential_store,
    publish_intake_key,
    publish_plaid_ready,
)
from support.db import Households, Urls, alembic_config
from support.plaid import FakePlaid, api_error
from support.privacy import open_accounts, users

KEK = Kek({1: bytes(range(32))})
NOW = datetime(2026, 12, 20, 15, 0, tzinfo=UTC)
PUBLIC = "public-sandbox-5c1e0000-test"
INSTITUTION = {"id": "ins_900001", "name": "Maple Trust Test Bank"}  # not a Rivera bank
ACCOUNTS = [
    {
        "id": "pl-acc-chq",
        "name": "Everyday Chequing",
        "mask": "0917",
        "type": "depository",
        "subtype": "checking",
    },
]

pytestmark = pytest.mark.integration


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def now(self) -> datetime:
        return self.at

    def today(self, tz: object = None) -> Any:  # pragma: no cover - unused
        return self.at.date()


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
    with psycopg.connect(u.admin) as c, c.transaction():
        # populate_extras wrote placeholder rows not sealed by this test's KEK.
        c.execute("DELETE FROM connection_credential")
        c.execute("DELETE FROM data_key")
        c.execute("DELETE FROM link_session")
    return Env(u, hh)


@pytest.fixture(autouse=True)
def plaid_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DG_ENV", "test")
    monkeypatch.delenv("DG_PLAID_ENV", raising=False)


def _user(key: str) -> uuid.UUID:
    import yaml  # noqa: PLC0415 - only for the seed's namespace

    data = yaml.safe_load(
        (Path(__file__).parents[3] / "seed" / "rivera_household.yaml").read_text()
    )
    return uuid.uuid5(uuid.UUID(data["meta"]["id_namespace"]), f"user:{key}")


@contextmanager
def _client(
    env: Env, household: uuid.UUID, role: str = "owner", user: str = "alex_user"
) -> Iterator[TestClient]:
    app = create_app(DatabaseSettings(app_url=env.urls.app))
    app.dependency_overrides[current_principal] = lambda: Principal(
        UserId(_user(user)), HouseholdId(household), role=role
    )
    with TestClient(app) as client:
        app.state.connectivity = SqlWorkspace(
            app.state.session_factory, None, build_adapters({}), clock=Clock(NOW)
        )
        yield client


def _worker(env: Env, fake: FakePlaid | None, job: Callable[..., Any]) -> Any:
    """One worker step on its own engine and loop: KEK, dg_cred and Plaid's fake."""

    async def go() -> Any:
        app_engine = make_engine(env.urls.app, pool_size=2)
        cred_engine = make_engine(env.urls.cred, pool_size=1)
        try:
            sessions = make_session_factory(app_engine)
            ws = SqlWorkspace(
                sessions, KEK, build_adapters({}, plaid=fake), clock=Clock(NOW), jobs=True
            )
            opener = IntakeOpener(KEK)
            await publish_intake_key(sessions, opener)
            await publish_plaid_ready(sessions, fake, NOW)  # type: ignore[arg-type]
            creds = credential_store(make_session_factory(cred_engine), ws)
            linker = PlaidLinker(fake) if fake is not None else None
            return await job(ws, linker, creds, opener)
        finally:
            await app_engine.dispose()
            await cred_engine.dispose()

    return asyncio.run(go())


def q(env: Env, sql: str, params: tuple[object, ...] = ()) -> list[tuple[Any, ...]]:
    with psycopg.connect(env.urls.admin) as c:
        return c.execute(sql, params).fetchall()  # type: ignore[arg-type]


async def _queue_repair(ws: SqlWorkspace, hh: uuid.UUID, conn: uuid.UUID) -> None:
    async with ws.tx(hh) as tx:
        await tx.jobs.sync(hh, conn, "repair")


def _items_created(env: Env) -> int:
    return int(
        q(env, "SELECT items_created FROM provider_quota WHERE environment = 'sandbox'")[0][0]
    )


def _link(c: TestClient, env: Env, fake: FakePlaid, hh: uuid.UUID) -> dict[str, Any]:
    """App: start, wait for the token, 'open Link', complete; worker steps in between."""
    r = c.post("/v1/link-sessions", json={}, headers={"Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 202, r.text
    session = r.json()
    sid = uuid.UUID(session["id"])
    assert session["status"] == "pending"
    assert session["link_token"] is None
    out = _worker(
        env, fake, lambda ws, linker, creds, op: linking.issue_token(ws, linker, creds, hh, sid)
    )
    assert out == "ready"
    ready = c.get(f"/v1/link-sessions/{sid}").json()
    assert ready["status"] == "ready"
    assert ready["link_token"] == "link-sandbox-fake"
    r = c.post(
        f"/v1/link-sessions/{sid}/complete",
        json={"public_token": PUBLIC, "institution": INSTITUTION, "accounts": ACCOUNTS},
    )
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "exchanging"
    assert r.json()["link_token"] is None
    return session


def _finish(env: Env, fake: FakePlaid, hh: uuid.UUID, sid: uuid.UUID) -> str:
    return _worker(
        env,
        fake,
        lambda ws, linker, creds, op: linking.finish_link(ws, linker, creds, op, hh, sid),
    )


def test_link_a_bank_end_to_end(env: Env) -> None:  # noqa: PLR0915 - one story
    hh = env.hh.a
    fake = FakePlaid()
    before = _items_created(env)
    with _client(env, hh) as c:
        providers = c.get("/v1/providers").json()["providers"]
        assert providers == [
            {
                "adapter": "plaid",
                "enabled": False,  # no worker has announced keys yet
                "environment": "sandbox",
                "budget": {
                    "environment": "sandbox",
                    "items_used": before,
                    "item_cap": 0,
                    "items_left": None,
                    "warning": None,
                },
            }
        ]
        session = _link(c, env, fake, hh)
        sid = uuid.UUID(session["id"])
        assert c.get("/v1/providers").json()["providers"][0]["enabled"] is True

        # The API stored the public token sealed: not readable in the database.
        sealed = q(env, "SELECT public_token_sealed FROM link_session WHERE id = %s", (sid,))
        assert PUBLIC.encode() not in bytes(sealed[0][0])
        audit = q(env, "SELECT meta::text FROM audit_log WHERE target_id = %s", (str(sid),))
        assert audit
        assert all(PUBLIC not in row[0] for row in audit)

        assert _finish(env, fake, hh, sid) == "linked"
        assert ("exchange_public_token", PUBLIC) in fake.calls
        done = c.get(f"/v1/link-sessions/{sid}").json()
        assert done["status"] == "done"
        conn = uuid.UUID(done["connection_id"])
        assert _items_created(env) == before + 1

        # The connection, its consent and its credential exist; the first sync is queued.
        row = q(
            env,
            "SELECT adapter, status::text, provider_meta ->> 'institution_ext_id', "
            "provider_item_ref IS NOT NULL, credential_ref IS NOT NULL FROM connection "
            "WHERE id = %s",
            (conn,),
        )
        assert row == [("plaid", "healthy", "ins_900001", True, True)]
        assert q(
            env, "SELECT count(*) FROM connection_credential WHERE connection_id = %s", (conn,)
        ) == [(1,)]
        jobs = q(
            env,
            "SELECT args ->> 'trigger' FROM procrastinate_jobs "
            "WHERE task_name = 'connectivity:sync_connection' AND args ->> 'connection_id' = %s",
            (str(conn),),
        )
        assert ("link",) in jobs

    # The worker's first sync brings in the Item's accounts and transactions, even when an
    # optional product fails; the run says which one.
    fake.errors["get_liabilities"] = PlaidTransportError("ReadTimeout")
    out = _worker(
        env,
        fake,
        lambda ws, linker, creds, op: sync.run_sync(ws, creds, hh, conn, "link"),
    )
    assert out.outcome == "success", out
    assert q(
        env,
        "SELECT outcome, error_code, error_detail FROM sync_run WHERE id = %s",
        (out.run_id,),
    ) == [("success", None, "liabilities: transport ReadTimeout")]
    txns = q(
        env,
        "SELECT t.amount_minor, t.void_reason FROM txn t JOIN account a ON a.id = t.account_id "
        "JOIN provider_account_link l ON l.account_id = a.id "
        "WHERE l.connection_id = %s AND t.posted_on = '2026-12-01' AND t.amount_minor < 0 "
        "ORDER BY t.amount_minor",
        (conn,),
    )
    # The duplicate Plaid withdrew is voided, not deleted; the real one stays.
    assert sorted((v or "") for _, v in txns) == ["", "provider_removed"]
    assert all(amount == -8640 for amount, _ in txns)
    plans = q(
        env,
        "SELECT a.registered_plan::text FROM account a JOIN provider_account_link l "
        "ON l.account_id = a.id WHERE l.connection_id = %s AND a.kind = 'investment'",
        (conn,),
    )
    assert plans == [("TFSA",)]
    followups = q(
        env,
        "SELECT count(*) FROM procrastinate_jobs WHERE args ->> 'trigger' = 'followup' "
        "AND args ->> 'connection_id' = %s",
        (str(conn),),
    )
    assert followups == [(3,)]
    # Follow-ups wait for hours under the connection's lock: a sync asked for meanwhile
    # (manual, repair, scheduled) must not queue behind them.
    with psycopg.connect(env.urls.admin) as c:  # its sync ran directly above
        c.execute(
            "DELETE FROM procrastinate_jobs WHERE args ->> 'trigger' = 'link' "
            "AND args ->> 'connection_id' = %s",
            (str(conn),),
        )
    _worker(env, fake, lambda ws, linker, creds, op: _queue_repair(ws, hh, conn))
    with psycopg.connect(env.urls.admin) as c:  # rolled back below
        c.execute(
            "DELETE FROM procrastinate_jobs WHERE status = 'todo' AND scheduled_at IS NULL "
            "AND args ->> 'trigger' IS DISTINCT FROM 'repair'"
        )
        c.execute(
            "UPDATE procrastinate_jobs SET scheduled_at = now() + interval '1 hour' "
            "WHERE args ->> 'trigger' = 'followup' AND args ->> 'connection_id' = %s",
            (str(conn),),
        )
        worker = c.execute("SELECT procrastinate_register_worker_v1()").fetchone()
        assert worker is not None
        job = c.execute(
            "SELECT args ->> 'trigger' "
            "FROM procrastinate_fetch_job_v2(ARRAY['sync']::varchar[], %s)",
            (worker[0],),
        ).fetchone()
        c.rollback()
    assert job == ("repair",)

    # Linking the same bank again for the same person: never exchanged, never counted.
    with _client(env, hh) as c:
        again = _link(c, env, fake, hh)
        fake.calls.clear()
        assert _finish(env, fake, hh, uuid.UUID(again["id"])) == "duplicate"
        assert not [x for x in fake.calls if x[0] == "exchange_public_token"]
        dup = c.get(f"/v1/link-sessions/{again['id']}").json()
        assert (dup["status"], dup["connection_id"]) == ("duplicate", str(conn))
    assert _items_created(env) == before + 1

    # Repair through Link's update mode keeps the connection.
    with _client(env, hh) as c:
        r = c.post(
            "/v1/link-sessions",
            json={"mode": "update", "connection_id": str(conn)},
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        assert r.status_code == 202, r.text
        usid = uuid.UUID(r.json()["id"])
        assert (
            _worker(
                env,
                fake,
                lambda ws, linker, creds, op: linking.issue_token(ws, linker, creds, hh, usid),
            )
            == "ready"
        )
        assert ("create_link_token", (fake.calls[-1][1][0], True)) == fake.calls[-1]
        r = c.post(f"/v1/link-sessions/{usid}/complete", json={"public_token": PUBLIC})
        assert r.status_code == 202, r.text
        assert _finish(env, fake, hh, usid) == "relinked"
        assert c.get(f"/v1/link-sessions/{usid}").json()["connection_id"] == str(conn)
    assert _items_created(env) == before + 1

    # Disconnect removes the Item at Plaid and forgets our copy of the token.
    fake.calls.clear()
    out = _worker(
        env,
        fake,
        lambda ws, linker, creds, op: linking.remove_at_provider(linker, creds, hh, conn, "plaid"),
    )
    assert fake.removed
    assert q(
        env, "SELECT count(*) FROM connection_credential WHERE connection_id = %s", (conn,)
    ) == [(0,)]


def test_plaid_refusing_at_the_trial_cap_ends_the_session_item_limit(env: Env) -> None:
    hh = env.hh.b
    fake = FakePlaid(
        errors={
            "exchange_public_token": api_error("TRIAL_CONNECTION_LIMIT", "RATE_LIMIT_EXCEEDED", 429)
        }
    )
    before = _items_created(env)
    with _client(env, hh) as c:
        session = _link(c, env, fake, hh)
        sid = uuid.UUID(session["id"])
        assert _finish(env, fake, hh, sid).startswith("failed")
        failed = c.get(f"/v1/link-sessions/{sid}").json()
        assert (failed["status"], failed["error_code"]) == ("failed", "item_limit")
    assert _items_created(env) == before


def test_unconfigured_worker_fails_the_session(env: Env) -> None:
    hh = env.hh.b
    with _client(env, hh) as c:
        r = c.post("/v1/link-sessions", json={}, headers={"Idempotency-Key": str(uuid.uuid4())})
        sid = uuid.UUID(r.json()["id"])
        out = _worker(
            env, None, lambda ws, linker, creds, op: linking.fail_unconfigured(ws, hh, sid)
        )
        assert out == "failed:provider_unavailable"
        assert c.get("/v1/providers").json()["providers"][0]["enabled"] is False
        exited = c.post(f"/v1/link-sessions/{sid}/exit", json={"error_code": "INSTITUTION_DOWN"})
        assert exited.status_code == 200
        assert exited.json()["status"] == "failed"  # already finished: exit changes nothing


def test_a_failed_attempt_keeps_plaids_ids_and_steps(env: Env) -> None:
    hh = env.hh.a
    steps = [
        {"name": "TRANSITION_VIEW", "at": "2026-12-20T10:00:05-05:00", "view": "CREDENTIAL"},
        {"name": "SUBMIT_MFA", "at": "2026-12-20T15:01:00Z", "mfa_type": "DEVICE"},
        {"name": "ERROR", "at": "2026-12-20T15:02:00Z", "error_code": "INVALID_MFA"},
    ]
    with _client(env, hh) as c:
        sid = c.post("/v1/link-sessions", json={}).json()["id"]
        url = f"/v1/link-sessions/{sid}"
        key = {"Idempotency-Key": str(uuid.uuid4())}
        body = {"provider_session_id": "sess-1", "events": steps[:2]}
        for _ in range(2):  # a retry of the same batch adds nothing
            r = c.post(f"{url}/events", json=body, headers=key)
            assert (r.status_code, r.json()) == (202, {"recorded": 2})
        # Free text and unknown fields never get in: they could carry what the person typed.
        for bad in (
            {"events": [{**steps[0], "view": "my bank password"}]},
            {"events": [{**steps[0], "institution_search_query": "x"}]},
            {"events": []},
        ):
            assert c.post(f"{url}/events", json=bad).status_code == 422
        r = c.post(
            f"{url}/exit",
            json={
                "error_code": "INVALID_MFA",
                "exit_status": "requires_code",
                "provider_session_id": "sess-1",
                "provider_request_id": "req-1",
                "institution_id": "ins_900001",
            },
        )
        assert (r.status_code, r.json()["status"]) == (200, "exited")
        # Link doesn't order its callbacks: a step may arrive after the exit.
        assert c.post(f"{url}/events", json={"events": steps[2:]}).json() == {"recorded": 1}
        row = q(
            env,
            "SELECT error_code, exit_status, provider_session_id, provider_request_id, "
            "institution_ext_id, events FROM link_session WHERE id = %s",
            (sid,),
        )[0]
        assert row[:5] == ("INVALID_MFA", "requires_code", "sess-1", "req-1", "ins_900001")
        assert [e["name"] for e in row[5]] == ["TRANSITION_VIEW", "SUBMIT_MFA", "ERROR"]
        assert row[5][0]["at"] == "2026-12-20T15:00:05+00:00"
        # A runaway loop fills up instead of growing without end.
        batch = {"events": steps[:1] * 50}
        recorded = [c.post(f"{url}/events", json=batch).json()["recorded"] for _ in range(10)]
        assert recorded == [50] * 9 + [0]
    with _client(env, hh, user="sam_user", role="adult") as c:
        assert c.post(f"{url}/events", json={"events": steps}).status_code == 404
    with _client(env, env.hh.b) as c:
        assert c.post(f"{url}/events", json={"events": steps}).status_code == 404


def test_sessions_belong_to_their_opener_and_household(env: Env) -> None:
    hh = env.hh.a
    with _client(env, hh) as c:
        r = c.post("/v1/link-sessions", json={}, headers={"Idempotency-Key": str(uuid.uuid4())})
        sid = r.json()["id"]
        r = c.post(f"/v1/link-sessions/{sid}/exit", json={"error_code": "USER_EXIT_1"})
        assert r.status_code == 200
        assert r.json()["status"] == "exited"
        # Bad input is refused before anything is stored.
        assert (
            c.post(f"/v1/link-sessions/{sid}/exit", json={"error_code": "a b"}).status_code == 422
        )
        bad = c.post("/v1/link-sessions", json={"mode": "update"})
        assert bad.status_code == 422
        assert c.post("/v1/link-sessions", json={"adapter": "flinks"}).status_code == 422
    with _client(env, hh, user="sam_user", role="adult") as c:
        assert c.get(f"/v1/link-sessions/{sid}").status_code == 404
    with _client(env, env.hh.b) as c:
        assert c.get(f"/v1/link-sessions/{sid}").status_code == 404
    with _client(env, hh, role="viewer") as c:
        assert c.post("/v1/link-sessions", json={}).status_code == 403
        assert c.get("/v1/providers").status_code == 200


def test_app_role_may_only_count_items(env: Env) -> None:
    with psycopg.connect(env.urls.app) as c:
        c.execute("UPDATE provider_quota SET items_created = items_created WHERE false")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), psycopg.connect(env.urls.app) as c:
        c.execute("UPDATE provider_quota SET item_cap = 99")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), psycopg.connect(env.urls.app) as c:
        c.execute("DELETE FROM provider_quota")


def test_a_joint_account_seen_twice_is_a_secondary_route_until_promoted(env: Env) -> None:
    """Alex links Lakeshore, where Sam's (broken) Plaid connection already brings in the
    joint chequing account ending 0917 (spec §3.6). Only an account Alex may see is matched:
    the fixture's is private, so here Sam opens it first."""
    hh = env.hh.b
    fake = FakePlaid()
    sam_conn = q(
        env,
        "SELECT c.id FROM connection c JOIN provider_account_link l ON l.connection_id = c.id "
        "WHERE c.household_id = %s AND c.adapter = 'plaid' AND l.mask = '0917'",
        (hh,),
    )[0][0]
    joint = q(
        env,
        "SELECT account_id FROM provider_account_link WHERE connection_id = %s AND mask = '0917'",
        (sam_conn,),
    )[0][0]
    open_accounts(env.urls, hh)
    # Sam's connection succeeded an hour ago: Alex's route waits as the secondary.
    with psycopg.connect(env.urls.admin) as c:
        c.execute(
            "UPDATE connection SET last_success_at = %s WHERE id = %s",
            (datetime(2026, 12, 20, 14, 0, tzinfo=UTC), sam_conn),
        )
    with _client(env, hh) as c:
        session = _link(c, env, fake, hh)
        sid = uuid.UUID(session["id"])
    # Link reported the Rivera bank (the duplicate guard is per person: Alex has no Lakeshore).
    with psycopg.connect(env.urls.admin) as c:
        c.execute(
            "UPDATE link_session SET institution_name = 'Lakeshore Credit Union' WHERE id = %s",
            (sid,),
        )
    assert _finish(env, fake, hh, sid) == "linked"
    conn = q(env, "SELECT connection_id FROM link_session WHERE id = %s", (sid,))[0][0]
    out = _worker(
        env, fake, lambda ws, linker, creds, op: sync.run_sync(ws, creds, hh, conn, "link")
    )
    assert out.outcome == "success", out
    roles = q(
        env,
        "SELECT account_id, role FROM provider_account_link "
        "WHERE connection_id = %s AND external_account_id = 'pl-acc-chq'",
        (conn,),
    )
    assert roles == [(joint, "secondary")]
    # Stored, not projected: the joint account has no transaction from Alex's route.
    assert q(
        env,
        "SELECT count(*) FROM txn WHERE account_id = %s AND source_ref LIKE %s",
        (joint, f"{conn}%"),
    ) == [(0,)]

    # Three days without a successful sync on Sam's route: Alex's becomes the primary.
    with psycopg.connect(env.urls.admin) as c:
        c.execute(
            "UPDATE connection SET last_success_at = %s WHERE id = %s",
            (datetime(2026, 12, 17, 14, 0, tzinfo=UTC), sam_conn),
        )
    out = _worker(
        env, fake, lambda ws, linker, creds, op: sync.run_sync(ws, creds, hh, conn, "followup")
    )
    assert out.outcome == "success", out
    assert q(
        env,
        "SELECT l.role FROM provider_account_link l WHERE l.account_id = %s "
        "AND l.unlinked_at IS NULL ORDER BY l.connection_id = %s DESC",
        (joint, conn),
    ) == [("primary",), ("secondary",)]
    assert q(
        env,
        "SELECT count(*) FROM procrastinate_jobs WHERE task_name = 'connectivity:reproject' "
        "AND args ->> 'connection_id' = %s AND args ? 'since'",
        (str(conn),),
    ) == [(1,)]

    # Sam's broken Plaid connection offers the statement route first.
    with _client(env, hh) as c:
        detail = c.get(f"/v1/connections/{sam_conn}").json()
        # Not a field of the detail: older apps decode it with additionalProperties false.
        assert "alternative_routes" not in detail
        routes = c.get(f"/v1/connections/{sam_conn}/alternatives").json()
        assert routes["routes"][0]["action"] == "import_statement"


class Scotia(FakePlaid):
    """Holdings fail, activity works, and one account's type is not in our table."""

    def _body(self, extra: dict[str, Any]) -> dict[str, Any]:
        body = super()._body(extra)
        for a in body["accounts"]:
            a["account_id"] = a["account_id"].replace("pl-", "sc-")
            if a["subtype"] == "tfsa":
                a["subtype"] = "qshr"
        for t in body.get("investment_transactions") or []:
            t["account_id"] = t["account_id"].replace("pl-", "sc-")
            t["investment_transaction_id"] = "sc" + t["investment_transaction_id"]
        if body.get("investment_transactions"):
            body["investment_transactions"][0] |= {
                "type": "cash",
                "subtype": "contribution",
                "name": "MONTHLY CONTRIBUTION",
            }
        for what in ("added", "modified", "removed"):
            body.pop(what, None)
        return body


def test_investments_arrive_while_holdings_fail(  # noqa: PLR0915 - one story
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dollarguru.entrypoints import plaid_cli  # noqa: PLC0415

    hh = env.hh.b
    fake = Scotia(inv_page=10)
    monkeypatch.setitem(INSTITUTION, "id", "ins_900002")  # no other test links this one
    monkeypatch.setitem(INSTITUTION, "name", "Harbour Trust Test Bank")

    def run(trigger: str, *, holdings: bool = False) -> None:
        if not holdings:
            fake.errors["get_holdings"] = api_error("INTERNAL_SERVER_ERROR", status=500)
        out = _worker(
            env, fake, lambda ws, linker, creds, op: sync.run_sync(ws, creds, hh, conn, trigger)
        )
        assert out.outcome == "success", out

    def findings(c: TestClient) -> list[dict[str, Any]]:
        found = c.get(f"/v1/accounts/{account}").json()["findings"]
        return [f for f in found if f["check"] == "unmapped_subtype"]

    with _client(env, hh) as c:
        session = _link(c, env, fake, hh)
        assert _finish(env, fake, hh, uuid.UUID(session["id"])) == "linked"
        done = c.get(f"/v1/link-sessions/{session['id']}").json()
        conn = uuid.UUID(done["connection_id"])
        run("link")
        rows = q(
            env,
            "SELECT t.description_raw, t.amount_minor, t.kind::text, t.account_id FROM txn t "
            "JOIN account a ON a.id = t.account_id JOIN provider_account_link l "
            "ON l.account_id = a.id WHERE l.connection_id = %s AND a.kind = 'investment'",
            (conn,),
        )
        [(wording, amount, kind, account)] = rows  # the two purchases stay inside the account
        assert (wording, amount, kind) == ("MONTHLY CONTRIBUTION", 30_100, "transfer")

        # The type was guessed: asked once, and a dismissal lasts over the next syncs.
        [finding] = findings(c)
        assert finding["detail"] == {"subtype": "qshr"}
        r = c.post(f"/v1/findings/{finding['id']}/dismiss")
        assert r.status_code == 200, r.text
        run("manual")
        assert findings(c) == []
        # Asked again after a reset of that answer, then confirmed: closed for good.
        with psycopg.connect(env.urls.admin) as db:
            db.execute("DELETE FROM data_quality_finding WHERE account_id = %s", (account,))
        run("manual")
        assert len(findings(c)) == 1
        path = f"/v1/accounts/{account}/confirm-type"
        with _client(env, env.hh.a) as other:
            assert other.post(path).status_code == 404
        with _client(env, hh, role="viewer") as viewer:
            assert viewer.post(path).status_code == 403
        assert c.post(path).json()["kind"] == "investment"
        assert findings(c) == []
        run("manual", holdings=True)
        assert findings(c) == []

    # The counts a person can paste: codes and types, no account name, amount or number.
    monkeypatch.setattr(plaid_cli, "load_kek", lambda: KEK)
    monkeypatch.setattr(DatabaseSettings, "load", lambda: DatabaseSettings(app_url=env.urls.app))
    report: Any = asyncio.run(plaid_cli._investments(hh))
    [mine] = [r for r in report if "investment / qshr" in r["accounts"]]
    assert mine["bank"] == "Harbour Trust Test Bank"  # Plaid's name: not a reference bank
    assert mine["calls"]["holdings"]["result"] == "OK"
    assert mine["accounts"]["investment / qshr"] == 1
    assert mine["activity"] == [
        {"type": "buy / buy", "rows": 2, "in_ledger": 0, "recognised": True},
        {"type": "cash / contribution", "rows": 1, "in_ledger": 1, "recognised": True},
    ]
    assert mine["holdings"] == {"cash": 1, "etf": 1}
    assert "TFSA" not in str(report)
    assert "301" not in str(report)
    # Operations sees how the calls answered, without whose they were.
    with psycopg.connect(env.urls.ops) as ops:
        codes = ops.execute("SELECT product_results ->> 'holdings' FROM sync_run").fetchall()
        assert ("INTERNAL_SERVER_ERROR",) in codes
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            ops.execute("SELECT household_id FROM sync_run")


def test_cli_budget_commands(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    from dollarguru.entrypoints import plaid_cli  # noqa: PLC0415

    monkeypatch.setenv("DG_DATABASE_URL_OWNER", env.urls.owner)
    rows = asyncio.run(plaid_cli._budget("set-cap", "production", 25))
    prod = next(r for r in rows if r["environment"] == "production")
    assert prod["item_cap"] == 25
    rows = asyncio.run(plaid_cli._budget("set-count", "production", 3))
    assert next(r for r in rows if r["environment"] == "production")["items_created"] == 3
    asyncio.run(plaid_cli._budget("set-cap", "production", 10))
    asyncio.run(plaid_cli._budget("set-count", "production", 0))
    with pytest.raises(SystemExit):
        asyncio.run(plaid_cli._budget("set-count", "production", -1))


def test_only_the_person_whose_login_it_is_can_sign_in_again(env: Env) -> None:
    """Link's update mode could add accounts to, or take over, someone else's login."""
    hh = env.hh.b
    open_accounts(env.urls, hh)
    # The fixture's connections name nobody; a real one always names who signed in.
    with psycopg.connect(env.urls.admin) as db:
        [(conn,)] = db.execute(
            "UPDATE connection c SET person_id = p.id FROM person p WHERE p.household_id = %s "
            "AND p.user_id = %s AND c.household_id = p.household_id AND c.person_id IS NULL "
            "AND c.display_name = (SELECT min(display_name) FROM connection WHERE "
            "household_id = c.household_id AND adapter = 'plaid' AND person_id IS NULL) "
            "RETURNING c.id",
            (hh, users(env.urls.admin, hh)[1]),
        ).fetchall()
    with _client(env, hh) as c:
        r = c.post("/v1/link-sessions", json={"mode": "update", "connection_id": str(conn)},
                   headers={"Idempotency-Key": str(uuid.uuid4())})  # fmt: skip
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "not_yours"
