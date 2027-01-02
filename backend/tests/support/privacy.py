"""Rivera's private savings account (Sam's), with a row in every table that holds account data."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import psycopg

from support.db import Urls, one, scoped


@dataclass(frozen=True)
class PrivateAccount:
    account: uuid.UUID
    alex: uuid.UUID  # the household's owner, who does not own the account
    sam: uuid.UUID
    sam_person: uuid.UUID
    connection: uuid.UUID
    params: dict[str, object]


def users(admin: str, household: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    """Alex (owner) and Sam (adult)."""
    with psycopg.connect(admin) as conn:
        return tuple(  # type: ignore[return-value]
            one(
                conn,
                "SELECT user_id FROM membership WHERE household_id = %s AND role = %s",
                (household, role),
            )
            for role in ("owner", "adult")
        )


def account_named(admin: str, household: uuid.UUID, name: str) -> uuid.UUID:
    with psycopg.connect(admin) as conn:
        return one(  # type: ignore[return-value]
            conn, "SELECT id FROM account WHERE household_id = %s AND name = %s", (household, name)
        )


def set_level(
    urls: Urls, household: uuid.UUID, user: uuid.UUID, account: uuid.UUID, level: str
) -> None:
    """What the owner `user` chose, as the app stores it."""
    with scoped(urls.app, household, user) as conn:
        done = conn.execute(
            "UPDATE account_ownership SET visibility = %s::visibility WHERE account_id = %s "
            "AND person_id IN (SELECT id FROM person WHERE user_id = %s)",
            (level, account, user),
        )
        assert done.rowcount == 1


def fill_private_account(admin: str, household: uuid.UUID) -> PrivateAccount:
    """Runs as the superuser, like `populate_extras`."""
    alex, sam = users(admin, household)
    new = uuid.uuid4
    connection, document, edit = new(), new(), new()
    with psycopg.connect(admin) as conn, conn.transaction():
        conn.execute("SELECT set_config('app.household_id', %s, true)", (str(household),))
        account = one(
            conn,
            "SELECT a.id FROM account a WHERE a.household_id = %s AND a.visibility = 'private' "
            "AND a.kind = 'depository'",
            (household,),
        )
        person = one(
            conn, "SELECT id FROM person WHERE household_id = %s AND user_id = %s", (household, sam)
        )
        txns = [
            r[0]
            for r in conn.execute(
                "SELECT id FROM txn WHERE account_id = %s ORDER BY id LIMIT 2", (account,)
            ).fetchall()
        ]
        other = one(
            conn,
            "SELECT t.id FROM txn t JOIN account a ON a.id = t.account_id "
            "WHERE t.household_id = %s AND a.visibility = 'shared' ORDER BY t.id LIMIT 1",
            (household,),
        )
        shared = one(
            conn,
            "SELECT id FROM account WHERE household_id = %s AND visibility = 'shared' LIMIT 1",
            (household,),
        )
        conn.execute(
            "DELETE FROM provider_account_link WHERE account_id = %s",
            (account,),
        )
        conn.execute(
            "INSERT INTO connection (id, household_id, person_id, adapter, display_name) "
            "VALUES (%s, %s, %s, 'fixture', 'Private bank')",
            (connection, household, person),
        )
        conn.execute(
            "INSERT INTO provider_account_link (connection_id, external_account_id, account_id, "
            "household_id) VALUES (%s, 'private-1', %s, %s)",
            (connection, account, household),
        )
        run = one(
            conn,
            "INSERT INTO sync_run (id, household_id, connection_id, started_at) "
            "VALUES (gen_random_uuid(), %s, %s, now()) RETURNING id",
            (household, connection),
        )
        conn.execute(
            "INSERT INTO raw_record (id, household_id, connection_id, sync_run_id, kind, "
            "external_id, payload_enc, payload_hash, key_version) VALUES (gen_random_uuid(), %s, "
            "%s, %s, 'wallet_tap', 'private', '\\x00', 'sha256:00', 1)",
            (household, connection, run),
        )
        consent = one(conn, "SELECT id FROM consent WHERE household_id = %s LIMIT 1", (household,))
        conn.execute(
            "INSERT INTO email_route (id, household_id, person_id, consent_id, connection_id, "
            "kind, address_token_hash, allowed_senders) VALUES (gen_random_uuid(), %s, %s, %s, "
            "%s, 'forwarding', %s, ARRAY['alerts.example'])",
            (household, person, consent, connection, "c" * 64),
        )
        conn.execute(
            "INSERT INTO link_suggestion (id, household_id, connection_id, external_account_id, "
            "new_account_id, candidate_account_id) VALUES (gen_random_uuid(), %s, %s, 'x', %s, %s)",
            (household, connection, account, shared),
        )
        conn.execute(
            "INSERT INTO txn_duplicate_review (id, household_id, txn_id, duplicate_of_txn_id, "
            "score, engine_version, status, decided_at, decided_by) VALUES (gen_random_uuid(), "
            "%s, %s, %s, 0.9, 'dedupe/1', 'dismissed', now(), 'test')",
            (household, txns[0], txns[1]),
        )
        conn.execute(
            "INSERT INTO data_quality_finding (id, household_id, account_id, check_kind, "
            "engine_version, inputs_hash) VALUES (gen_random_uuid(), %s, %s, 'stale_liability', "
            "'data_quality/1', 'sha256:00')",
            (household, account),
        )
        conn.execute(
            "INSERT INTO transfer_link (id, household_id, out_txn_id, in_txn_id, method, "
            "confidence, status) VALUES (gen_random_uuid(), %s, %s, %s, 'user', 1, 'broken')",
            (household, txns[0], other),
        )
        conn.execute(
            "INSERT INTO ledger_edit (id, household_id, actor, action) "
            "VALUES (%s, %s, %s, 'categorize')",
            (edit, household, f"user:{sam}"),
        )
        conn.execute(
            "INSERT INTO txn_annotation (txn_id, version, household_id, author, edit_id) "
            "SELECT %s, COALESCE(max(version), 0) + 1, %s, %s, %s FROM txn_annotation "
            "WHERE txn_id = %s",
            (txns[0], household, f"user:{sam}", edit, txns[0]),
        )
        conn.execute(
            "INSERT INTO txn_split (txn_id, version, line, household_id, category_id, "
            "amount_minor) SELECT t.id, (SELECT max(version) FROM txn_annotation "
            "WHERE txn_id = t.id), 1, t.household_id, (SELECT id FROM category "
            "WHERE key = 'groceries' AND household_id IS NULL), t.amount_minor "
            "FROM txn t WHERE t.id = %s",
            (txns[0],),
        )
        conn.execute(
            "INSERT INTO txn_enrichment (txn_id, household_id, bank_description) "
            "VALUES (%s, %s, 'PRIVATE') ON CONFLICT (txn_id) DO NOTHING",
            (txns[0], household),
        )
        conn.execute(
            "INSERT INTO budget_pick (budget_id, txn_id, household_id, included, author) "
            "SELECT id, %s, %s, true, 'system:test' FROM budget WHERE household_id = %s LIMIT 1 "
            "ON CONFLICT DO NOTHING",
            (txns[1], household, household),
        )
        conn.execute(
            "INSERT INTO document (id, household_id, person_id, format, blob_id, key_version, "
            "content_hmac, bytes, captured_via, uploaded_by) VALUES (%s, %s, %s, 'csv', %s, 1, "
            "%s, 10, 'upload', %s)",
            (document, household, person, "d" * 64, "e" * 64, f"user:{sam}"),
        )
        conn.execute(
            "INSERT INTO extraction (id, household_id, document_id, version, extractor, status) "
            "VALUES (gen_random_uuid(), %s, %s, 1, 'csv:test@1', 'needs_review')",
            (household, document),
        )
        conn.execute(
            "INSERT INTO import_batch (id, household_id, document_id, status, format, created_by) "
            "VALUES (gen_random_uuid(), %s, %s, 'ready', 'csv', %s)",
            (household, document, f"user:{sam}"),
        )
        conn.execute(
            "INSERT INTO link_session (id, household_id, user_id, adapter, mode, status, "
            "expires_at) VALUES (gen_random_uuid(), %s, %s, 'plaid', 'create', 'pending', now())",
            (household, sam),
        )
        conn.execute(
            "INSERT INTO consent (id, household_id, person_id, kind, granted_at) "
            "VALUES (gen_random_uuid(), %s, %s, 'llm_document_extraction', now())",
            (household, person),
        )
        conn.execute(
            "INSERT INTO rule (id, household_id, priority, conditions, actions, origin, status, "
            "person_id) VALUES (gen_random_uuid(), %s, 0, "
            '\'{"merchant": "name:private shop"}\', \'{"set_category": "groceries"}\', '
            "'learned', 'proposed', %s)",
            (household, person),
        )
    params: dict[str, object] = {
        "a": account, "c": connection, "u": f"user:{sam}", "p": person, "e": edit,
    }  # fmt: skip
    return PrivateAccount(account, alex, sam, person, connection, params)  # type: ignore[arg-type]


def open_accounts(urls: Urls, household: uuid.UUID) -> None:
    """Sam opens the savings account and the TFSA, so a test can work on the whole fixture."""
    _, sam = users(urls.admin, household)
    with scoped(urls.app, household, sam) as conn:
        conn.execute(
            "UPDATE account_ownership SET visibility = 'shared' WHERE person_id IN "
            "(SELECT id FROM person WHERE user_id = %s)",
            (sam,),
        )
