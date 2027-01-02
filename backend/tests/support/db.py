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
    cred: str  # dg_cred: connection credentials only (M1.1)
    sched: str  # dg_sched: due connections only (M1.1)
    compact: str  # dg_compact: /v1/sync log cleanup only (M1.1)


@dataclass(frozen=True)
class Households:
    a: uuid.UUID
    b: uuid.UUID


@contextmanager
def scoped(
    url: str,
    household: uuid.UUID | None = None,
    user: uuid.UUID | None = None,
    *,
    full: bool = False,
) -> Iterator[psycopg.Connection]:
    """One transaction with the settings db.session sets. `full`: like a background job, which
    also sees the accounts people keep private (docs/specs/M1.12.md §3.2)."""
    with psycopg.connect(url) as conn, conn.transaction():
        conn.execute(
            "SELECT set_config('app.household_id', %s, true), "
            "set_config('app.user_id', %s, true), set_config('app.full_view', %s, true)",
            (
                "" if household is None else str(household),
                "" if user is None else str(user),
                "on" if full else "",
            ),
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
            "external_id, payload_enc, payload_hash, key_version) VALUES (%s, %s, %s, %s, "
            "'wallet_tap', 'tap-1', '\\x00', 'sha256:00', 1)",
            (uuid.uuid4(), household, i["connection"], sync_run),
        )
        conn.execute(
            "INSERT INTO household_invitation (id, household_id, role, display_name, relationship, "
            "household_name, invited_by, invited_by_name, code_hash, created_at, expires_at) "
            "SELECT gen_random_uuid(), h.id, 'adult', 'Guest', 'other', h.name, (SELECT user_id "
            "FROM membership WHERE household_id = h.id ORDER BY user_id LIMIT 1), 'Owner', "
            "sha256(h.id::text::bytea), now(), now() + interval '7 days' "
            "FROM household h WHERE h.id = %s",
            (household,),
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
        # M1.1 tables (synthetic bytes; no real key or secret).
        conn.execute(
            "INSERT INTO data_key (household_id, purpose, version, kek_version, wrapped) "
            "VALUES (%s, 'payload', 1, 1, %s)",
            (household, bytes(60)),
        )
        conn.execute(
            "INSERT INTO connection_credential (connection_id, household_id, key_version, "
            "secret_enc) VALUES (%s, %s, 1, '\\x01')",
            (i["connection"], household),
        )
        txns = [
            r[0]
            for r in conn.execute(
                "SELECT id FROM txn WHERE household_id = %s ORDER BY id LIMIT 2", (household,)
            ).fetchall()
        ]
        conn.execute(
            "INSERT INTO txn_duplicate_review (id, household_id, txn_id, duplicate_of_txn_id, "
            "score, engine_version, status, decided_at, decided_by) "
            "VALUES (%s, %s, %s, %s, 0.9, 'dedupe/1', 'dismissed', now(), 'test')",
            (uuid.uuid4(), household, txns[0], txns[1]),
        )
        accounts = [
            r[0]
            for r in conn.execute(
                "SELECT id FROM account WHERE household_id = %s ORDER BY id LIMIT 2", (household,)
            ).fetchall()
        ]
        conn.execute(
            "INSERT INTO data_quality_finding (id, household_id, account_id, check_kind, "
            "engine_version, inputs_hash) VALUES (%s, %s, %s, 'missing_balance', "
            "'data_quality/1', 'sha256:00')",
            (uuid.uuid4(), household, accounts[0]),
        )
        conn.execute(
            "INSERT INTO link_suggestion (id, household_id, connection_id, external_account_id, "
            "new_account_id, candidate_account_id) VALUES (%s, %s, %s, 'ext-test', %s, %s)",
            (uuid.uuid4(), household, i["connection"], accounts[0], accounts[1]),
        )
        # M1.2 tables (synthetic: no file, no key; hashes are made up).
        document, usage, extraction = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        conn.execute(
            "INSERT INTO document (id, household_id, format, blob_id, key_version, content_hmac, "
            "bytes, captured_via, uploaded_by) VALUES (%s, %s, 'csv', %s, 1, %s, 10, 'upload', "
            "'system:test')",
            (document, household, "a" * 64, hashlib.sha256(str(household).encode()).hexdigest()),
        )
        conn.execute(
            "INSERT INTO llm_usage (id, household_id, purpose, model, input_tokens, "
            "output_tokens, cost_micros, document_id) VALUES (%s, %s, 'statement_extraction', "
            "'test-model', 1, 1, 1, %s)",
            (usage, household, document),
        )
        conn.execute(
            "INSERT INTO extraction (id, household_id, document_id, version, extractor, status, "
            "llm_usage_id) VALUES (%s, %s, %s, 1, 'csv:test@1', 'needs_review', %s)",
            (extraction, household, document, usage),
        )
        conn.execute(
            "INSERT INTO import_profile (id, household_id, header_signature, mapping, created_by) "
            "VALUES (%s, %s, %s, '{}', 'system:test')",
            (uuid.uuid4(), household, "b" * 32),
        )
        conn.execute(
            "INSERT INTO import_batch (id, household_id, document_id, extraction_id, status, "
            "format, created_by) VALUES (%s, %s, %s, %s, 'ready', 'csv', 'system:test')",
            (uuid.uuid4(), household, document, extraction),
        )
        conn.execute(
            "INSERT INTO link_session (id, household_id, user_id, adapter, mode, status, "
            "expires_at) VALUES (%s, %s, %s, 'plaid', 'create', 'pending', now())",
            (uuid.uuid4(), household, uuid.uuid4()),
        )
        # M1.8 tables.
        conn.execute(
            "INSERT INTO ledger_edit (id, household_id, actor, action) "
            "VALUES (%s, %s, 'system:test', 'test')",
            (uuid.uuid4(), household),
        )
        conn.execute(
            "INSERT INTO txn_enrichment (txn_id, household_id, bank_description) "
            "VALUES (%s, %s, 'TEST')",
            (txns[0], household),
        )
        conn.execute(
            "INSERT INTO category_suggestion (id, household_id, descriptor, direction, "
            "account_kind, model, taxonomy_version, llm_usage_id) VALUES (%s, %s, 'test', 'out', "
            "'depository', 'test-model', 'test', %s)",
            (uuid.uuid4(), household, usage),
        )
        # M1.9 tables.
        budget, line = uuid.uuid4(), uuid.uuid4()
        conn.execute(
            "INSERT INTO budget (id, household_id, name, period_type, start_on, archived_at, "
            "created_by) VALUES (%s, %s, 'Test', 'monthly', '2020-01-01', now(), 'system:test')",
            (budget, household),
        )
        conn.execute(
            "INSERT INTO budget_version (budget_id, version, household_id, applies_from, "
            "total_minor, currency, author) "
            "VALUES (%s, 1, %s, '2020-01-01', 100, 'CAD', 'system:test')",
            (budget, household),
        )
        conn.execute(
            "INSERT INTO budget_line (budget_id, version, line_id, household_id, position, "
            "planned_minor) VALUES (%s, 1, %s, %s, 0, 100)",
            (budget, line, household),
        )
        conn.execute(
            "INSERT INTO budget_line_category (budget_id, version, category_id, line_id, "
            "household_id) SELECT %s, 1, id, %s, %s FROM category "
            "WHERE key = 'groceries' AND household_id IS NULL",
            (budget, line, household),
        )
        conn.execute(
            "INSERT INTO budget_pick (budget_id, txn_id, household_id, included, author) "
            "VALUES (%s, %s, %s, true, 'system:test')",
            (budget, txns[0], household),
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
