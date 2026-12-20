"""Integration fixtures: a real Postgres 19, migrated to head, with two Rivera households.

The server comes from DG_TEST_DATABASE_URL (a superuser URL, e.g. the Compose dev server or a CI
service) or, when unset, from a throwaway testcontainers Postgres 19 (needs Docker). Each test
session gets its own database, owned by dg_owner, so runs never share state.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import secrets
import sys
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from urllib.parse import quote, urlsplit, urlunsplit

import psycopg
import pytest
import yaml
from alembic import command

from dollarguru.entrypoints.refdata import load_refdata, load_rulesets
from support.db import Households, Urls, alembic_config, populate_extras

REPO = Path(__file__).resolve().parents[3]
ROLES_SQL = REPO / "infra" / "postgres" / "roles.sql"
IMAGE = "postgres:19@sha256:4ea94de574c17f0372722806c949757050fbb1cd7648410fe45d6bba275cc00e"

# Test-only role passwords for a throwaway server. Never used anywhere real.
PASSWORDS = {
    "dg_owner": "owner-test-only-pw",
    "dg_app": "app-test-only-pw",
    "dg_dispatcher": "dispatcher-test-only-pw",
    "dg_auth": "auth-test-only-pw",
    "dg_fx": "fx-test-only-pw",
    "dg_queue": "queue-test-only-pw",
    "dg_backup": "backup-test-only-pw",
    "dg_ops": "ops-test-only-pw",
    "dg_jobctl": "jobctl-test-only-pw",
    "dg_cred": "cred-test-only-pw",
    "dg_sched": "sched-test-only-pw",
    "dg_compact": "compact-test-only-pw",
}


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    here = Path(__file__).parent
    for item in items:
        if here in Path(str(item.fspath)).parents:
            item.add_marker(pytest.mark.integration)


def with_login(url: str, user: str, password: str, dbname: str | None = None) -> str:
    parts = urlsplit(url)
    host = parts.hostname or "localhost"
    netloc = f"{quote(user)}:{quote(password)}@{host}" + (f":{parts.port}" if parts.port else "")
    path = f"/{dbname}" if dbname else parts.path
    return urlunsplit(("postgresql", netloc, path, "", ""))


@pytest.fixture(scope="session")
def server_url() -> Iterator[str]:
    url = os.environ.get("DG_TEST_DATABASE_URL")
    if url:
        yield url
        return
    from testcontainers.community.postgres import PostgresContainer  # noqa: PLC0415

    with PostgresContainer(IMAGE, driver=None) as pg:
        yield pg.get_connection_url()


def ensure_roles(server: str) -> None:
    with psycopg.connect(server, autocommit=True) as conn:
        for role, pw in PASSWORDS.items():
            conn.execute(
                "SELECT set_config(%s, %s, false)", (f"dg.{role.removeprefix('dg_')}_password", pw)
            )
        conn.execute(ROLES_SQL.read_text())  # type: ignore[arg-type] - repo file, no params


def create_database(server: str) -> str:
    name = f"dg_test_{secrets.token_hex(4)}"
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}" OWNER dg_owner')  # type: ignore[arg-type]
        roles = (
            "dg_app, dg_dispatcher, dg_auth, dg_fx, dg_queue, dg_ops, dg_jobctl, dg_backup, "
            "dg_cred, dg_sched, dg_compact"
        )
        conn.execute(f'GRANT CONNECT ON DATABASE "{name}" TO {roles}')  # type: ignore[arg-type]
    admin = with_login(server, *_admin_login(server), dbname=name)
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute("ALTER SCHEMA public OWNER TO dg_owner")
        conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    return name


def drop_database(server: str, name: str) -> None:
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')  # type: ignore[arg-type]


def _admin_login(server: str) -> tuple[str, str]:
    parts = urlsplit(server)
    return parts.username or "postgres", parts.password or ""


def urls_for(server: str, dbname: str) -> Urls:
    return Urls(
        admin=with_login(server, *_admin_login(server), dbname=dbname),
        owner=with_login(server, "dg_owner", PASSWORDS["dg_owner"], dbname),
        app=with_login(server, "dg_app", PASSWORDS["dg_app"], dbname),
        dispatcher=with_login(server, "dg_dispatcher", PASSWORDS["dg_dispatcher"], dbname),
        auth=with_login(server, "dg_auth", PASSWORDS["dg_auth"], dbname),
        fx=with_login(server, "dg_fx", PASSWORDS["dg_fx"], dbname),
        queue=with_login(server, "dg_queue", PASSWORDS["dg_queue"], dbname),
        backup=with_login(server, "dg_backup", PASSWORDS["dg_backup"], dbname),
        ops=with_login(server, "dg_ops", PASSWORDS["dg_ops"], dbname),
        jobctl=with_login(server, "dg_jobctl", PASSWORDS["dg_jobctl"], dbname),
        cred=with_login(server, "dg_cred", PASSWORDS["dg_cred"], dbname),
        sched=with_login(server, "dg_sched", PASSWORDS["dg_sched"], dbname),
        compact=with_login(server, "dg_compact", PASSWORDS["dg_compact"], dbname),
    )


@pytest.fixture(scope="session")
def fresh_db_factory(server_url: str) -> Iterator[object]:
    """Make extra empty databases (owned by dg_owner) for migration tests."""
    ensure_roles(server_url)
    made: list[str] = []

    def make() -> Urls:
        name = create_database(server_url)
        made.append(name)
        return urls_for(server_url, name)

    yield make
    for name in made:
        drop_database(server_url, name)


@pytest.fixture(scope="session")
def urls(server_url: str) -> Iterator[Urls]:
    ensure_roles(server_url)
    name = create_database(server_url)
    u = urls_for(server_url, name)
    command.upgrade(alembic_config(u.owner), "head")
    yield u
    drop_database(server_url, name)


def _rivera_module() -> ModuleType:
    path = REPO / "seed" / "tools" / "check_rivera.py"
    spec = importlib.util.spec_from_file_location("check_rivera", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_rivera"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def households(urls: Urls) -> Households:
    """Rivera (household A) and a Rivera clone under other ids (household B)."""
    return load_households(urls)


@pytest.fixture(scope="session")
def household_loader() -> Callable[[Urls], Households]:
    """For tests that need Rivera A and B in a database of their own."""
    return load_households


def load_households(urls: Urls) -> Households:
    """Load reference data, rulesets and the two Rivera households into `urls`' database."""
    # System reference data first: the fixture's transactions use system category keys.
    asyncio.run(load_refdata(urls.owner))
    asyncio.run(load_rulesets(urls.owner))
    rivera = _rivera_module()
    data = yaml.safe_load((REPO / "seed" / "rivera_household.yaml").read_text())
    fx_a = rivera.Fixture(data)
    fx_b = rivera.Fixture(data, "b")
    rivera.load_postgres(fx_a, urls.owner)
    rivera.load_postgres(fx_b, urls.owner, include_platform=False)
    hh = Households(
        uuid.UUID(fx_a.uid("household", data["household"]["key"])),
        uuid.UUID(fx_b.uid("household", data["household"]["key"])),
    )
    populate_extras(urls.admin, hh.a)
    populate_extras(urls.admin, hh.b)
    return hh
