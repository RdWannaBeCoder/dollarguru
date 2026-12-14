"""Database helpers for integration tests (synthetic data only)."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import psycopg
from alembic.config import Config

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"


def alembic_config(owner_url: str) -> Config:
    cfg = Config(str(ALEMBIC_INI))
    cfg.attributes["url"] = owner_url
    return cfg


@dataclass(frozen=True)
class Urls:
    admin: str  # superuser on the test database (bypasses RLS: test setup only)
    owner: str
    app: str
    dispatcher: str
    auth: str
    fx: str
    queue: str
    backup: str  # dg_backup: reads everything (BYPASSRLS), writes only ops_run (M0.6)
    ops: str
    jobctl: str


@dataclass(frozen=True)
class Households:
    a: uuid.UUID
    b: uuid.UUID


@contextmanager
def scoped(
    url: str, household: uuid.UUID | None = None, user: uuid.UUID | None = None
) -> Iterator[psycopg.Connection]:
    """One transaction with app.household_id / app.user_id set, like db.session does."""
    with psycopg.connect(url) as conn, conn.transaction():
        conn.execute(
            "SELECT set_config('app.household_id', %s, true), set_config('app.user_id', %s, true)",
            ("" if household is None else str(household), "" if user is None else str(user)),
        )
        yield conn


def one(conn: psycopg.Connection, sql: str, params: tuple[object, ...] = ()) -> object:
    row = conn.execute(sql, params).fetchone()  # type: ignore[arg-type] - test SQL
    assert row is not None
    return row[0]


def ids(admin: str, household: uuid.UUID) -> dict[str, uuid.UUID]:
    """One existing person, consent, connection, account and txn of a household."""
    with psycopg.connect(admin) as conn:
        found: dict[str, uuid.UUID] = {}
        for key, table in (
            ("person", "person"),
            ("consent", "consent"),
            ("connection", "connection"),
            ("account", "account"),
            ("txn", "txn"),
        ):
            row = conn.execute(
                f"SELECT id FROM {table} WHERE household_id = %s ORDER BY id LIMIT 1",  # type: ignore[arg-type]
                (household,),
            ).fetchone()
            assert row is not None, f"no {table} in household {household}"
            found[key] = row[0]
        user = conn.execute(
            "SELECT user_id FROM membership WHERE household_id = %s ORDER BY user_id LIMIT 1",
            (household,),
        ).fetchone()
        assert user is not None
        found["user"] = user[0]
        return found


def populate_extras(admin: str, household: uuid.UUID) -> None:
    """Give a seeded household at least one row in every table Rivera does not fill.

    Runs as the superuser (bypasses RLS) so the isolation tests have rows on both sides.
    """
    i = ids(admin, household)
    sync_run = uuid.uuid4()
    insight = uuid.uuid4()
    token_hash = hashlib.sha256(f"token-{household}".encode()).hexdigest()
    with psycopg.connect(admin) as conn, conn.transaction():
        conn.execute(
            "SELECT set_config('app.household_id', %s, true)", (str(household),)
        )  # for app_household() in triggers
        conn.execute(
            "INSERT INTO sync_run (id, household_id, connection_id, started_at) "
            "VALUES (%s, %s, %s, now())",
            (sync_run, household, i["connection"]),
        )
        conn.execute(
            "INSERT INTO raw_record (id, household_id, connection_id, sync_run_id, kind, "
            "external_id, payload_enc, payload_hash) VALUES (%s, %s, %s, %s, 'wallet_tap', "
            "'tap-1', '\\x00', 'sha256:00')",
            (uuid.uuid4(), household, i["connection"], sync_run),
        )
        conn.execute(
            "INSERT INTO financial_event (id, household_id, kind, source_engine) "
            "VALUES (%s, %s, 'bill_due', 'test')",
            (uuid.uuid4(), household),
        )
        conn.execute(
            "INSERT INTO insight (id, household_id, detector, severity, title, body_md, facts, "
            "dedupe_key) VALUES (%s, %s, 'test', 'info', 't', 'b', '{}', %s)",
            (insight, household, f"test:{household}"),
        )
        conn.execute(
            "INSERT INTO notification (id, household_id, user_id, insight_id, channel, "
            "scheduled_for) VALUES (%s, %s, %s, %s, 'apns', now())",
            (uuid.uuid4(), household, i["user"], insight),
        )
        conn.execute(
            "INSERT INTO email_route (id, household_id, person_id, consent_id, connection_id, "
            "kind, address_token_hash, allowed_senders) VALUES (%s, %s, %s, %s, %s, "
            "'forwarding', %s, ARRAY['alerts.example'])",
            (uuid.uuid4(), household, i["person"], i["consent"], i["connection"], token_hash),
        )
        conn.execute(
            "INSERT INTO category (id, household_id, name, grp) "
            "VALUES (%s, %s, 'Household-only category', 'discretionary')",
            (uuid.uuid4(), household),
        )
        conn.execute(
            "INSERT INTO audit_log (household_id, actor, action, row_hash) "
            "VALUES (%s, 'system:test', 'seed', '')",
            (household,),
        )
        event = conn.execute(
            "INSERT INTO outbox_event (household_id, aggregate, type, payload, processed_at) "
            "VALUES (%s, 'test', 'test.seeded', '{}', now()) RETURNING id",
            (household,),
        ).fetchone()
        assert event is not None
        conn.execute(
            "INSERT INTO outbox_delivery (event_id, consumer, household_id, delivered_at) "
            "VALUES (%s, 'test.consumer', %s, now())",
            (event[0], household),
        )


def new_household(admin: str, name: str = "Test household") -> uuid.UUID:
    """An empty household (no people or accounts), for tests that need a clean chain."""
    hh = uuid.uuid4()
    with psycopg.connect(admin) as conn, conn.transaction():
        conn.execute("INSERT INTO household (id, name) VALUES (%s, %s)", (hh, name))
    return hh
