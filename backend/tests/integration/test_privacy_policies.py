"""Person-level privacy, enforced by the database (docs/specs/M1.12.md §3.2).

Every table that holds data of an account is read as the account's owner, as another member of
the household and with no person at all. The catalogue test fails when a new table with account
data has neither a policy nor a written reason here.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass

import psycopg
import pytest
from psycopg import errors

from support.db import Households, Urls, one, scoped
from support.privacy import fill_private_account, set_level

# table -> a condition that picks the rows belonging to the private account (%(a)s), its
# connection (%(c)s) or its owner's upload (%(u)s).
TXNS = "SELECT id FROM txn WHERE account_id = %(a)s"
ACCOUNT_ROWS = {
    "account": "id = %(a)s",
    "account_ownership": "account_id = %(a)s",
    "provider_account_link": "account_id = %(a)s",
    "balance_observation": "account_id = %(a)s",
    "link_suggestion": "%(a)s IN (new_account_id, candidate_account_id)",
}
ACTIVITY_ROWS = {
    "txn": "account_id = %(a)s",
    "txn_annotation": f"txn_id IN ({TXNS})",
    "txn_split": f"txn_id IN ({TXNS})",
    "txn_enrichment": f"txn_id IN ({TXNS})",
    "txn_duplicate_review": f"txn_id IN ({TXNS})",
    "transfer_link": f"out_txn_id IN ({TXNS}) OR in_txn_id IN ({TXNS})",
    "data_quality_finding": "account_id = %(a)s",
    "budget_pick": f"txn_id IN ({TXNS})",
    "ledger_edit": "id = %(e)s",
}
CONNECTION_ROWS = {
    "connection": "id = %(c)s",
    "sync_run": "connection_id = %(c)s",
    "raw_record": "connection_id = %(c)s",
    "email_route": "connection_id = %(c)s",
}
PERSON_ROWS = {
    "import_batch": "created_by = %(u)s",
    "document": "uploaded_by = %(u)s",
    "extraction": "document_id IN (SELECT id FROM document WHERE uploaded_by = %(u)s)",
    "link_session": "user_id::text = replace(%(u)s, 'user:', '')",
    "rule": "person_id = %(p)s",
    "consent": "person_id = %(p)s AND kind = 'llm_document_extraction'",
}
# Tables that point at an account, a transaction, a connection or a file without a policy.
EXPLAINED = {
    "connection_credential": "dg_app has no rights on it",
    "llm_usage": "token counts and cost; the monthly cap needs the household's sum",
}


@dataclass(frozen=True)
class Rig:
    urls: Urls
    hh: uuid.UUID
    alex: uuid.UUID
    sam: uuid.UUID
    account: uuid.UUID
    params: dict[str, object]


@pytest.fixture(scope="module")
def rig(
    fresh_db_factory: Callable[[], Urls], household_loader: Callable[[Urls], Households]
) -> Rig:
    from alembic import command  # noqa: PLC0415

    from support.db import alembic_config  # noqa: PLC0415

    urls = fresh_db_factory()
    command.upgrade(alembic_config(urls.owner), "head")
    hh = household_loader(urls).a
    made = fill_private_account(urls.admin, hh)
    return Rig(urls, hh, made.alex, made.sam, made.account, made.params)


def _count(rig: Rig, table: str, where: str, user: uuid.UUID | None, *, full: bool = False) -> int:
    with scoped(rig.urls.app, rig.hh, user, full=full) as conn:
        row = conn.execute(f"SELECT count(*) FROM {table} WHERE {where}", rig.params).fetchone()  # type: ignore[arg-type]
    assert row is not None
    return int(row[0])


ALL = {**ACCOUNT_ROWS, **ACTIVITY_ROWS, **CONNECTION_ROWS, **PERSON_ROWS}


@pytest.mark.parametrize("table", ALL)
def test_private_rows_are_their_owners_alone(rig: Rig, table: str) -> None:
    where = ALL[table]
    everything = _count(rig, table, where, None, full=True)
    assert everything > 0, f"{table}: the private account needs a row"
    assert _count(rig, table, where, rig.sam) == everything
    assert _count(rig, table, where, rig.alex) == 0  # a household owner, and still nothing
    assert _count(rig, table, where, None) == 0  # nobody named: closed


@pytest.mark.parametrize("table", ALL)
def test_others_cannot_change_private_rows(rig: Rig, table: str) -> None:
    for sql in (f"UPDATE {table} SET household_id = household_id", f"DELETE FROM {table}"):
        try:
            with scoped(rig.urls.app, rig.hh, rig.alex) as conn:
                assert conn.execute(f"{sql} WHERE {ALL[table]}", rig.params).rowcount == 0  # type: ignore[arg-type]
        except errors.InsufficientPrivilege:
            pass


def test_nothing_can_be_filed_in_an_account_you_cannot_see(rig: Rig) -> None:
    with (
        pytest.raises(errors.InsufficientPrivilege),
        scoped(rig.urls.app, rig.hh, rig.alex) as conn,
    ):
        conn.execute(
            "INSERT INTO balance_observation (account_id, household_id, as_of, current_minor, "
            "currency, source) VALUES (%s, %s, now(), 1, 'CAD', 'manual')",
            (rig.account, rig.hh),
        )


@pytest.mark.parametrize("table", ALL)
def test_balance_only_shows_the_account_and_hides_its_activity(rig: Rig, table: str) -> None:
    if table in PERSON_ROWS:
        pytest.skip("follows the person, not the account")
    set_level(rig.urls, rig.hh, rig.sam, rig.account, "balance_only")
    try:
        seen = _count(rig, table, ALL[table], rig.alex)
        if table in ACTIVITY_ROWS:
            assert seen == 0
        else:
            assert seen == _count(rig, table, ALL[table], None, full=True)
    finally:
        set_level(rig.urls, rig.hh, rig.sam, rig.account, "private")


def test_an_owner_without_a_login_cannot_hide_an_account(rig: Rig) -> None:
    """Nobody could open it again, so it stays Shared whatever is asked."""
    with psycopg.connect(rig.urls.admin) as conn:
        conn.execute("SELECT set_config('app.household_id', %s, true)", (str(rig.hh),))
        child = one(
            conn, "SELECT id FROM person WHERE household_id = %s AND user_id IS NULL", (rig.hh,)
        )
        account = one(
            conn,
            "INSERT INTO account (id, household_id, name, kind, currency, visibility) "
            "VALUES (gen_random_uuid(), %s, 'Child', 'depository', 'CAD', 'private') RETURNING id",
            (rig.hh,),
        )
        conn.execute(
            "INSERT INTO account_ownership (account_id, person_id, household_id, share_bps, "
            "visibility) VALUES (%s, %s, %s, 10000, 'private')",
            (account, child, rig.hh),
        )
        level = one(conn, "SELECT visibility::text FROM account WHERE id = %s", (account,))
        conn.rollback()
    assert level == "shared"


def test_the_strictest_owner_decides(rig: Rig) -> None:
    with psycopg.connect(rig.urls.admin) as conn:
        conn.execute("SELECT set_config('app.household_id', %s, true)", (str(rig.hh),))
        alex = one(
            conn,
            "SELECT id FROM person WHERE household_id = %s AND user_id = %s",
            (rig.hh, rig.alex),
        )
        conn.execute(
            "INSERT INTO account_ownership (account_id, person_id, household_id, share_bps, "
            "visibility) VALUES (%s, %s, %s, 1, 'shared')",
            (rig.account, alex, rig.hh),
        )
        level = one(conn, "SELECT visibility::text FROM account WHERE id = %s", (rig.account,))
        # And nobody can set the result directly.
        conn.execute("UPDATE account SET visibility = 'shared' WHERE id = %s", (rig.account,))
        forced = one(conn, "SELECT visibility::text FROM account WHERE id = %s", (rig.account,))
        conn.rollback()
    assert (level, forced) == ("private", "private")


def test_catalogue_every_table_with_account_data_has_a_policy(rig: Rig) -> None:
    parents = ("account", "txn", "connection", "document", "import_batch", "txn_annotation")
    with psycopg.connect(rig.urls.admin) as conn:
        pointing = {
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT conrelid::regclass::text FROM pg_constraint "
                "WHERE contype = 'f' AND confrelid::regclass::text = ANY (%s)",
                (list(parents),),
            ).fetchall()
        } | set(parents)
        guarded = {
            r[0]
            for r in conn.execute(
                "SELECT polrelid::regclass::text FROM pg_policy WHERE NOT polpermissive "
                "AND polname = 'person_view'"
            ).fetchall()
        }
    assert pointing - guarded == set(EXPLAINED)
    assert set(ALL) <= guarded


def test_category_answers_from_claude_are_for_jobs_only(rig: Rig) -> None:
    """They are keyed by the wording of a purchase, with no account to check it against."""
    assert _count(rig, "category_suggestion", "true", None, full=True) > 0
    for user in (rig.sam, rig.alex, None):
        assert _count(rig, "category_suggestion", "true", user) == 0
