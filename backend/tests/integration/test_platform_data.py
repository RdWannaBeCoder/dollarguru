"""M0.5 platform data against a real Postgres 19: reference data, rulesets, roles, FX job,
transactional job defer and the reference API (docs/specs/M0.5.md §7)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from importlib import resources

import httpx
import procrastinate
import psycopg
import pytest
import yaml
from fastapi.testclient import TestClient
from psycopg import errors

from dollarguru.contexts.connectivity.infrastructure.link_store import SqlLinkStore
from dollarguru.contexts.platform.application import refdata
from dollarguru.contexts.platform.application.jobs import defer
from dollarguru.contexts.platform.domain.refdata import LoadReport, RefdataError, reference_id
from dollarguru.contexts.platform.infrastructure import tasks as platform_tasks
from dollarguru.contexts.platform.infrastructure.audit_store import SqlAuditStore
from dollarguru.contexts.platform.infrastructure.boc_valet import ValetClient
from dollarguru.contexts.platform.infrastructure.jobs import (
    SqlJobQueue,
    WorkerResources,
    build_app,
    configure,
)
from dollarguru.contexts.platform.infrastructure.refdata_store import SqlRefdataStore
from dollarguru.contexts.tax.application import rulesets
from dollarguru.contexts.tax.domain.ruleset import RulesetError, parse_ruleset
from dollarguru.contexts.tax.infrastructure.ruleset_store import SqlRulesetStore
from dollarguru.core.clock import FixedClock
from dollarguru.core.ids import HouseholdId, UserId
from dollarguru.db.engine import SessionFactory, make_engine, make_session_factory
from dollarguru.db.session import household_scope, system_scope
from dollarguru.db.settings import DatabaseSettings
from dollarguru.db.web import Principal, current_principal
from dollarguru.entrypoints.api import create_app
from dollarguru.entrypoints.refdata import load_refdata
from support.db import Households, Urls, one, scoped

# ---------------------------------------------------------------------------- reference data


def test_reference_data_is_loaded(urls: Urls, households: Households) -> None:
    del households
    with psycopg.connect(urls.admin) as conn:
        assert one(conn, "SELECT count(*) FROM currency") == len(refdata.read_files()[0].currencies)
        assert one(conn, "SELECT name FROM currency WHERE code = 'CAD'") == "Canadian dollar"
        assert one(conn, "SELECT routing FROM institution WHERE key = 'rbc'") == [
            "plaid",
            "file",
            "email",
        ]
        assert (
            one(
                conn,
                "SELECT count(*) FROM category c JOIN category p ON p.id = c.parent_id "
                "WHERE p.key = 'rental'",
            )
            == 13
        )
        groceries = reference_id("category", "groceries")
        assert (
            one(conn, "SELECT default_category_id FROM merchant WHERE key = 'loblaws'") == groceries
        )


def test_a_second_load_changes_nothing(urls: Urls, households: Households) -> None:
    del households
    import asyncio  # noqa: PLC0415 - sync test driving the async loader

    report = asyncio.run(load_refdata(urls.owner))
    assert not report.changed


def test_loads_are_audited_on_the_system_chain(urls: Urls, households: Households) -> None:
    del households
    with psycopg.connect(urls.admin) as conn:
        assert (
            one(
                conn,
                "SELECT count(*) FROM audit_log WHERE household_id IS NULL "
                "AND action = 'refdata.load'",
            )
            == 1
        )


@pytest.mark.anyio
async def test_removing_a_key_fails_and_retiring_it_archives(
    fresh_db_factory: object,
) -> None:
    from alembic import command  # noqa: PLC0415

    from support.db import alembic_config  # noqa: PLC0415

    u: Urls = fresh_db_factory()  # type: ignore[operator]
    command.upgrade(alembic_config(u.owner), "head")
    texts = {
        name: (resources.files("dollarguru.refdata") / name).read_text(encoding="utf-8")
        for name in refdata.FILES
    }
    engine = make_engine(u.owner, pool_size=1)
    factory = make_session_factory(engine)

    async def load(t: dict[str, str]) -> LoadReport:
        bundle, sha = refdata.read_files(t)
        async with system_scope(factory) as s:
            return await refdata.load(SqlRefdataStore(s), SqlAuditStore(s), bundle, sha)

    try:
        first = await load(texts)
        assert first.inserted["category"] > 80
        async with system_scope(factory) as s:  # a bank's Plaid id finds it, whatever its name
            by_id = await SqlLinkStore(s).institution_for("plaid", "ins_40", "Another name")
        with psycopg.connect(u.admin) as conn:
            tangerine = one(conn, "SELECT id FROM institution WHERE key = 'tangerine'")
        assert by_id == tangerine
        cats = yaml.safe_load(texts["categories.yaml"])
        bills = next(c for c in cats["categories"] if c["key"] == "bills")
        bills["children"] = [c for c in bills["children"] if c["key"] != "bank_fees"]
        removed = {**texts, "categories.yaml": yaml.safe_dump(cats)}
        with pytest.raises(RefdataError, match="bank_fees"):
            await load(removed)
        cats["retired"] = ["bank_fees"]
        report = await load({**texts, "categories.yaml": yaml.safe_dump(cats)})
        assert report.archived == {"category": 1}
        with psycopg.connect(u.admin) as conn:
            assert one(conn, "SELECT archived FROM category WHERE key = 'bank_fees'") is True
    finally:
        await engine.dispose()


def test_system_categories_are_shared_and_read_only_for_the_app(
    urls: Urls, households: Households
) -> None:
    for hh in (households.a, households.b):
        with scoped(urls.app, hh) as conn:
            assert one(conn, "SELECT count(*) FROM category WHERE key = 'groceries'") == 1
    with pytest.raises(errors.InsufficientPrivilege), scoped(urls.app, households.a) as conn:
        conn.execute(
            "INSERT INTO category (id, household_id, key, name, grp) "
            "VALUES (%s, NULL, 'sneaky', 'Sneaky', 'essential')",
            (uuid.uuid4(),),
        )
    with scoped(urls.app, households.a) as conn:
        assert conn.execute("UPDATE category SET name = 'x' WHERE key = 'groceries'").rowcount == 0


@pytest.mark.parametrize(
    ("sql", "violation"),
    [
        (
            "INSERT INTO institution (id, key, name, country, kind, routing) VALUES "
            "(gen_random_uuid(), 'x_bank', 'X', 'CA', 'bank', '[\"wallet\"]')",
            errors.CheckViolation,
        ),
        (
            "INSERT INTO institution (id, key, name, country, kind) VALUES "
            "(gen_random_uuid(), 'x_bank', 'X', 'CA', 'casino')",
            errors.CheckViolation,
        ),
        (
            "INSERT INTO institution (id, key, name, country, kind) VALUES "
            "(gen_random_uuid(), 'X Bank', 'X', 'CA', 'bank')",
            errors.CheckViolation,
        ),
        (
            "INSERT INTO institution (id, key, name, country, kind) VALUES "
            "(gen_random_uuid(), 'rbc', 'X', 'CA', 'bank')",
            errors.UniqueViolation,
        ),
    ],
)
def test_institution_constraints(
    urls: Urls, households: Households, sql: str, violation: type[Exception]
) -> None:
    del households
    with pytest.raises(violation), psycopg.connect(urls.owner) as conn:
        conn.execute(sql)  # type: ignore[arg-type] - literal test SQL


# ---------------------------------------------------------------------------- roles


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE fx_rate SET rate = 2",
        "DELETE FROM fx_rate",
        "SELECT count(*) FROM person",
        "SELECT count(*) FROM audit_log",
        "INSERT INTO currency (code, name, minor_units) VALUES ('XTS', 'Test', 2)",
        "SELECT count(*) FROM procrastinate_jobs",
    ],
)
def test_dg_fx_can_do_nothing_but_add_rates(urls: Urls, sql: str) -> None:
    with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.fx) as conn:
        conn.execute(sql)  # type: ignore[arg-type] - literal test SQL


def test_dg_fx_can_add_and_read_rates(urls: Urls, households: Households) -> None:
    del households
    with psycopg.connect(urls.fx) as conn, conn.transaction() as tx:
        conn.execute(
            "INSERT INTO fx_rate (base, quote, as_of, rate, source, source_ref) "
            "VALUES ('GBP', 'CAD', '2001-01-02', 2.2, 'manual', 'test')"
        )
        assert one(conn, "SELECT count(*) FROM fx_rate WHERE as_of = '2001-01-02'") == 1
        raise psycopg.Rollback(tx)


@pytest.mark.parametrize(
    ("url_attr", "sql"),
    [
        ("app", "INSERT INTO fx_rate (base, quote, as_of, rate, source, source_ref) "
         "VALUES ('GBP', 'CAD', '2001-01-03', 2.2, 'manual', 'x')"),
        ("app", "SELECT task_name FROM procrastinate_jobs"),
        ("app", "UPDATE procrastinate_jobs SET status = 'failed'"),
        ("queue", "SELECT count(*) FROM person"),
        ("queue", "SELECT count(*) FROM fx_rate"),
    ],
)  # fmt: skip
def test_other_roles_stay_in_their_lane(urls: Urls, url_attr: str, sql: str) -> None:
    with (
        pytest.raises(errors.InsufficientPrivilege),
        psycopg.connect(getattr(urls, url_attr)) as conn,
    ):
        conn.execute(sql)  # type: ignore[arg-type] - literal test SQL


def test_procrastinate_functions_are_not_public(urls: Urls) -> None:
    with psycopg.connect(urls.admin) as conn:
        public = conn.execute(
            "SELECT p.proname FROM pg_proc p WHERE p.proname LIKE 'procrastinate\\_%' "
            "AND has_function_privilege('public', p.oid, 'EXECUTE')"
        ).fetchall()
    assert public == []


# ---------------------------------------------------------------------------- rulesets


@pytest.mark.anyio
async def test_rulesets_load_activate_and_read(urls: Urls, households: Households) -> None:
    del households
    engine = make_engine(urls.owner, pool_size=1)
    try:
        factory = make_session_factory(engine)
        async with system_scope(factory) as s:
            # The conftest load already stored the packaged versions: nothing new.
            assert await rulesets.load(SqlRulesetStore(s), rulesets.read_packaged()) == []
            with pytest.raises(RulesetError, match="no active"):
                await rulesets.active_ca(SqlRulesetStore(s), 2026)
            await rulesets.activate(SqlRulesetStore(s), "CA", 2026, "2026.1")
            active = await rulesets.active_ca(SqlRulesetStore(s), 2026)
            assert str(active.rrsp_dollar_limit) == "33810.00 CAD"
            changed = rulesets.read_packaged()[0]
            files = {"meta": changed.meta.model_dump(), "x": {"sources": {"s": {
                "url": "https://www.canada.ca/a", "title": "t", "retrieved": date(2026, 1, 1)}},
                "v": {"value": "1.00", "unit": "cad", "source": "s"}}}  # fmt: skip
            with pytest.raises(RulesetError, match="bump"):
                await rulesets.load(SqlRulesetStore(s), [parse_ruleset(files)])
            raise _Rollback
    except _Rollback:
        pass
    finally:
        await engine.dispose()
    with psycopg.connect(urls.app) as conn:  # the app role can read versions
        assert one(conn, "SELECT count(*) FROM rule_set_version WHERE jurisdiction = 'CA'") == 2


class _Rollback(Exception):  # noqa: N818 - control flow for a test transaction
    pass


# ---------------------------------------------------------------------------- FX job


@dataclass
class Workers:
    app: SessionFactory
    fx: SessionFactory


@pytest.fixture
async def workers(urls: Urls) -> AsyncIterator[Workers]:
    app_engine, fx_engine = make_engine(urls.app, pool_size=2), make_engine(urls.fx, pool_size=1)
    yield Workers(make_session_factory(app_engine), make_session_factory(fx_engine))
    await app_engine.dispose()
    await fx_engine.dispose()


def _valet(prices: dict[str, dict[str, str]]) -> ValetClient:
    """A Valet stand-in serving `prices` (date -> series -> value) for any requested range."""

    def handle(request: httpx.Request) -> httpx.Response:
        start = request.url.params["start_date"]
        end = request.url.params["end_date"]
        obs = [
            {"d": d, **{s: {"v": v} for s, v in series.items()}}
            for d, series in sorted(prices.items())
            if start <= d <= end
        ]
        return httpx.Response(200, json={"observations": obs})

    http = httpx.AsyncClient(
        base_url="https://www.bankofcanada.ca/valet/", transport=httpx.MockTransport(handle)
    )
    return ValetClient(http, backoff_base=0)


TODAY = datetime(2026, 12, 13, 15, 0, tzinfo=UTC)
PRICES = {
    "2026-12-10": {"FXUSDCAD": "1.3698", "FXEURCAD": "1.4530"},
    "2026-12-11": {"FXUSDCAD": "1.3712", "FXEURCAD": "1.4541", "FXXAUCAD": "3500.1"},
}


@pytest.mark.anyio
async def test_fx_job_end_to_end(urls: Urls, households: Households, workers: Workers) -> None:
    del households
    res = WorkerResources(workers.app, workers.fx, FixedClock(TODAY))
    report = await platform_tasks.run_fx_refresh(res, _valet(PRICES), since=date(2026, 12, 10))
    assert (report.inserted, report.skipped_series) == (4, {"FXXAUCAD"})
    again = await platform_tasks.run_fx_refresh(res, _valet(PRICES))
    assert (again.start, again.inserted) == (date(2026, 12, 12), 0)
    revised = {**PRICES, "2026-12-11": {"FXUSDCAD": "1.3713", "FXEURCAD": "1.4541"}}
    rerun = await platform_tasks.run_fx_refresh(res, _valet(revised), since=date(2026, 12, 10))
    assert [(r.base, str(r.stored), str(r.published)) for r in rerun.revisions] == [
        ("USD", "1.3712000000", "1.3713")
    ]
    with psycopg.connect(urls.admin) as conn:
        assert one(
            conn, "SELECT rate FROM fx_rate WHERE base = 'USD' AND as_of = '2026-12-11'"
        ) == Decimal("1.3712")
        assert (
            one(conn, "SELECT source_ref FROM fx_rate WHERE base = 'EUR' AND as_of = '2026-12-10'")
            == "boc_valet:FXEURCAD"
        )
        assert (
            one(
                conn,
                "SELECT count(*) FROM audit_log WHERE household_id IS NULL "
                "AND action = 'fx.revision_ignored'",
            )
            == 1
        )


@pytest.fixture
def api(urls: Urls, households: Households) -> Iterator[TestClient]:
    app = create_app(DatabaseSettings(app_url=urls.app))
    app.state.clock = FixedClock(TODAY)
    app.dependency_overrides[current_principal] = lambda: Principal(
        UserId(uuid.uuid4()), HouseholdId(households.a)
    )
    with TestClient(app) as c:
        c.app.state.clock = FixedClock(TODAY)  # type: ignore[attr-defined]
        yield c


def test_fx_rate_endpoint(api: TestClient, urls: Urls) -> None:
    with psycopg.connect(urls.fx) as conn:  # the rates the FX test would have stored
        conn.execute(
            "INSERT INTO fx_rate (base, quote, as_of, rate, source, source_ref) VALUES "
            "('USD','CAD','2026-12-11',1.3712,'boc_valet','boc_valet:FXUSDCAD'), "
            "('EUR','CAD','2026-12-11',1.4541,'boc_valet','boc_valet:FXEURCAD') "
            "ON CONFLICT DO NOTHING"
        )
    body = api.get("/v1/fx/rates", params={"base": "USD"}).json()
    assert body == {
        "base": "USD",
        "quote": "CAD",
        "rate": "1.3712",
        "as_of": "2026-12-11",
        "source": "boc_valet",
        "source_refs": ["boc_valet:FXUSDCAD"],
        "derived": False,
    }
    cross = api.get("/v1/fx/rates", params={"base": "USD", "quote": "EUR"}).json()
    assert cross["derived"] is True
    assert abs(Decimal(cross["rate"]) - Decimal("1.3712") / Decimal("1.4541")) < Decimal("1E-8")
    assert api.get("/v1/fx/rates", params={"base": "USD", "on": "2020-01-01"}).status_code == 404
    assert api.get("/v1/fx/rates", params={"base": "XTS"}).status_code == 422
    assert api.get("/v1/fx/rates", params={"base": "usd"}).status_code == 422


def test_reference_endpoints(api: TestClient) -> None:
    currencies = api.get("/v1/reference/currencies").json()
    assert {"code": "JPY", "name": "Japanese yen", "minor_units": 0} in currencies
    institutions = {i["key"]: i for i in api.get("/v1/reference/institutions").json()}
    assert institutions["scotiabank"]["routing"] == ["plaid", "file", "email"]
    categories = api.get("/v1/reference/categories").json()
    rental = [c for c in categories if c["key"] == "rental_insurance"]
    assert rental[0]["tax_hint"] == "CA.T776.8690"
    assert rental[0]["system"] is True


# ---------------------------------------------------------------------------- job queue


@pytest.mark.anyio
async def test_defer_is_transactional_and_the_worker_runs_the_job_once(
    urls: Urls, households: Households, workers: Workers
) -> None:
    ran: list[str] = []
    bp = procrastinate.Blueprint()

    @bp.task(name="touch")
    async def touch(household_id: str) -> None:
        ran.append(household_id)

    with pytest.raises(_Rollback):
        async with household_scope(workers.app, HouseholdId(households.a)) as s:
            await defer(SqlJobQueue(s), "test:touch", household_id=households.a)
            raise _Rollback
    async with household_scope(workers.app, HouseholdId(households.a)) as s:
        job_id = await defer(SqlJobQueue(s), "test:touch", household_id=households.a)
    assert job_id > 0
    with psycopg.connect(urls.admin) as conn:
        assert (
            one(conn, "SELECT count(*) FROM procrastinate_jobs WHERE task_name = 'test:touch'") == 1
        )

    configure(WorkerResources(workers.app, workers.fx, FixedClock(TODAY)))
    app = build_app(urls.queue, {"test": bp})
    try:
        async with app.open_async():
            await app.run_worker_async(
                wait=False, install_signal_handlers=False, queues=["default"]
            )
    finally:
        configure(None)
    assert ran == [str(households.a)]
    with psycopg.connect(urls.admin) as conn:
        assert (
            one(conn, "SELECT status::text FROM procrastinate_jobs WHERE id = %s", (job_id,))
            == "succeeded"
        )
