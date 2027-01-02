"""Tenant isolation (NFR-004/005, INV-07) and the RLS fixes F1-F6 of docs/specs/M0.3.md."""

from __future__ import annotations

import uuid

import psycopg
import pytest
from psycopg import errors

from support.db import Households, Urls, ids, one, scoped

# Reference data shared by all households: no household_id, the app can only read it.
GLOBAL_TABLES = {
    "alembic_version",
    "currency",
    "fx_rate",
    "institution",
    "merchant",
    "rule_set_version",
    "ops_run",  # M0.6: backup, drill, deploy and catch-up records (no household data)
    "sync_epoch",
    "institution_notice",  # M1.1: operator-written notes per institution (no household data)
    "intake_key",  # M1.2: the worker's public intake key (no household data)
    "provider_quota",  # M1.3: Plaid's deployment-wide Item count (no household data)
    # Procrastinate's job queue (M0.5): no household_id, no RLS. Job args carry ids only
    # (contexts/platform/domain/jobs.py) and dg_app can insert jobs but not read them.
    "procrastinate_events",
    "procrastinate_jobs",
    "procrastinate_periodic_defers",
    "procrastinate_workers",
}
# Tables without household_id that still carry user data and therefore need RLS.
USER_TABLES_WITHOUT_HOUSEHOLD_ID = {"app_user"}
# Tables that belong to a login, not a household (M0.4 §4.4): isolated by user_id. The catalogue
# test fails when a new user_id table is missing here, so it cannot skip the two-user test.
USER_SCOPED_TABLES = [
    "auth_device",
    "auth_session",
    "idempotency_key",
    "operator_grant",
    "webauthn_credential",
]
# Sign-in internals: no household or user owns the rows, and dg_app has no rights at all.
AUTH_INTERNAL_TABLES = {"auth_challenge"}
# Every table with household_id. The catalogue test fails when a new one is missing here, so a
# new table cannot skip the isolation test below.
HOUSEHOLD_TABLES = [
    "account",
    "account_ownership",
    "audit_log",
    "balance_observation",
    "budget",
    "budget_line",
    "budget_line_category",
    "budget_pick",
    "budget_version",
    "category",
    "category_suggestion",
    "connection",
    "consent",
    "data_key",
    "data_quality_finding",
    "document",
    "email_route",
    "extraction",
    "financial_event",
    "household_invitation",
    "import_batch",
    "import_profile",
    "insight",
    "ledger_edit",
    "link_session",
    "link_suggestion",
    "llm_usage",
    "membership",
    "notification",
    "outbox_delivery",
    "outbox_event",
    "person",
    "provider_account_link",
    "raw_record",
    "rule",
    "sync_change",
    "sync_run",
    "transfer_link",
    "txn",
    "txn_annotation",
    "txn_duplicate_review",
    "txn_enrichment",
    "txn_split",
]
# Household tables the app role cannot touch at all; their isolation is tested with their role.
CRED_TABLES = ["connection_credential"]  # M1.1: dg_cred only
# Tables that also hold rows every household can read (household_id IS NULL).
SHARED_ROWS = {"category", "sync_change"}


def test_catalogue_every_table_is_global_or_protected(urls: Urls) -> None:
    with psycopg.connect(urls.admin) as conn:
        tables = conn.execute(
            """SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
                      EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid
                              AND a.attname = 'household_id' AND NOT a.attisdropped),
                      (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid)
               FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'"""
        ).fetchall()
    # auth_session carries the household a session acts in, but belongs to its login.
    with_household = [
        *sorted(t for t, _, _, has_hh, _ in tables if has_hh and t not in USER_SCOPED_TABLES),
        "household",
    ]
    assert sorted(with_household) == sorted([*HOUSEHOLD_TABLES, *CRED_TABLES, "household"])
    with psycopg.connect(urls.admin) as conn:
        with_user = {
            r[0]
            for r in conn.execute(
                """SELECT c.relname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid
                   WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'
                   AND a.attname = 'user_id' AND NOT a.attisdropped"""
            ).fetchall()
        }
    # Every user_id table is either a household table, a user-scoped table or sign-in internal.
    assert with_user - set(HOUSEHOLD_TABLES) == set(USER_SCOPED_TABLES) | AUTH_INTERNAL_TABLES
    for name, rls, forced, has_hh, policies in tables:
        if name in GLOBAL_TABLES:
            assert not has_hh, f"{name} is global but has household_id"
            continue
        allowed = (
            USER_TABLES_WITHOUT_HOUSEHOLD_ID
            | set(USER_SCOPED_TABLES)
            | AUTH_INTERNAL_TABLES
            | {"household"}
        )
        assert has_hh or name in allowed, name
        assert rls, f"{name}: RLS must be enabled"
        assert forced, f"{name}: RLS must be forced"
        assert policies > 0, f"{name}: no policy"


def _counts(urls: Urls, table: str, hh: Households) -> tuple[int, int, int]:
    with psycopg.connect(urls.admin) as conn:
        a = one(conn, f"SELECT count(*) FROM {table} WHERE household_id = %s", (hh.a,))
        b = one(conn, f"SELECT count(*) FROM {table} WHERE household_id = %s", (hh.b,))
        shared = one(conn, f"SELECT count(*) FROM {table} WHERE household_id IS NULL")
    return int(str(a)), int(str(b)), int(str(shared))


@pytest.mark.parametrize("table", [*HOUSEHOLD_TABLES, *CRED_TABLES])
def test_two_household_isolation(urls: Urls, households: Households, table: str) -> None:
    role_url = urls.cred if table in CRED_TABLES else urls.app
    a, b, shared = _counts(urls, table, households)
    assert a > 0, f"{table}: seed household A first"
    assert b > 0, f"{table}: seed household B first"
    visible_shared = shared if table in SHARED_ROWS else 0

    # The widest view a session can have: it still ends at the household (M1.12 §3.2).
    # Reads: household A sees its rows (plus shared rows), never B's.
    with scoped(role_url, households.a, full=True) as conn:
        assert one(conn, f"SELECT count(*) FROM {table}") == a + visible_shared
        assert (
            one(conn, f"SELECT count(*) FROM {table} WHERE household_id = %s", (households.b,)) == 0
        )

    # No household set: nothing (and no error, F5).
    with scoped(role_url) as conn:
        assert one(conn, f"SELECT count(*) FROM {table} WHERE household_id IS NOT NULL") == 0

    # Writes to B's rows touch nothing (or are not allowed at all on append-only tables).
    for stmt in (
        f"UPDATE {table} SET household_id = household_id WHERE household_id = %s",
        f"DELETE FROM {table} WHERE household_id = %s",
    ):
        try:
            with scoped(role_url, households.a, full=True) as conn:
                assert conn.execute(stmt, (households.b,)).rowcount == 0  # type: ignore[arg-type]
        except errors.InsufficientPrivilege:
            pass

    # Inserting a copy of one of A's rows filed under B is refused by the policy.
    copy = (
        f"INSERT INTO {table} SELECT (jsonb_populate_record(NULL::{table}, "
        f"to_jsonb(x) || jsonb_build_object('household_id', %s::text))).* "
        f"FROM {table} x WHERE household_id = %s LIMIT 1"
    )
    with (
        pytest.raises(errors.InsufficientPrivilege),
        scoped(role_url, households.a, full=True) as conn,
    ):
        conn.execute(copy, (str(households.b), households.a))  # type: ignore[arg-type]


def test_rows_of_another_household_cannot_be_referenced(urls: Urls, households: Households) -> None:
    """F6: foreign keys bypass RLS, so they carry household_id."""
    other = ids(urls.admin, households.b)
    mine = ids(urls.admin, households.a)
    with (
        pytest.raises(errors.ForeignKeyViolation),
        scoped(urls.app, households.a, full=True) as conn,
    ):
        conn.execute(
            "INSERT INTO account_ownership (account_id, person_id, household_id, share_bps) "
            "VALUES (%s, %s, %s, 10000)",
            (other["account"], mine["person"], households.a),
        )
    with (
        pytest.raises(errors.ForeignKeyViolation),
        scoped(urls.app, households.a, full=True) as conn,
    ):
        conn.execute(
            "INSERT INTO txn_annotation (txn_id, version, household_id, author) "
            "VALUES (%s, 99, %s, 'user:test')",
            (other["txn"], households.a),
        )


def test_unset_setting_on_a_pooled_connection_is_not_an_error(
    urls: Urls, households: Households
) -> None:
    """F5: after a transaction-local set_config the setting reads back as '' (not NULL)."""
    with psycopg.connect(urls.app) as conn:
        with conn.transaction():
            conn.execute("SELECT set_config('app.household_id', %s, true)", (str(households.a),))
            assert int(str(one(conn, "SELECT count(*) FROM account"))) > 0
        assert one(conn, "SELECT current_setting('app.household_id', true)") == ""
        assert one(conn, "SELECT count(*) FROM account") == 0


class TestCategories:
    """F1/F2: shared taxonomy rows stay visible; nobody but the seed writes them."""

    def test_system_rows_visible_to_every_household(
        self, urls: Urls, households: Households
    ) -> None:
        _, _, shared = _counts(urls, "category", households)
        for hh in (households.a, households.b, None):
            with scoped(urls.app, hh) as conn:
                assert (
                    one(conn, "SELECT count(*) FROM category WHERE household_id IS NULL") == shared
                )

    def test_app_cannot_write_system_rows(self, urls: Urls, households: Households) -> None:
        with pytest.raises(errors.InsufficientPrivilege), scoped(urls.app, households.a) as conn:
            conn.execute(
                "INSERT INTO category (id, household_id, name, grp) "
                "VALUES (%s, NULL, 'x', 'income')",
                (uuid.uuid4(),),
            )
        with scoped(urls.app, households.a) as conn:
            assert (
                conn.execute("UPDATE category SET name = 'x' WHERE household_id IS NULL").rowcount
                == 0
            )
            assert conn.execute("DELETE FROM category WHERE household_id IS NULL").rowcount == 0

    def test_parent_must_be_system_or_same_household(
        self, urls: Urls, households: Households
    ) -> None:
        with psycopg.connect(urls.admin) as conn:
            b_cat = one(
                conn, "SELECT id FROM category WHERE household_id = %s LIMIT 1", (households.b,)
            )
        with pytest.raises(errors.ForeignKeyViolation), scoped(urls.app, households.a) as conn:
            conn.execute(
                "INSERT INTO category (id, household_id, parent_id, name, grp) "
                "VALUES (%s, %s, %s, 'child', 'income')",
                (uuid.uuid4(), households.a, b_cat),
            )

    def test_merchant_default_category_must_be_system(
        self, urls: Urls, households: Households
    ) -> None:
        with psycopg.connect(urls.admin) as conn:
            private = one(
                conn, "SELECT id FROM category WHERE household_id = %s LIMIT 1", (households.a,)
            )
        with pytest.raises(errors.ForeignKeyViolation), psycopg.connect(urls.owner) as conn:
            conn.execute(
                "INSERT INTO merchant (id, canonical_name, default_category_id) "
                "VALUES (%s, 'm', %s)",
                (uuid.uuid4(), private),
            )

    def test_split_category_from_another_household_is_refused(
        self, urls: Urls, households: Households
    ) -> None:
        with psycopg.connect(urls.admin) as conn:
            b_cat = one(
                conn, "SELECT id FROM category WHERE household_id = %s LIMIT 1", (households.b,)
            )
            split = conn.execute(
                "SELECT txn_id, version FROM txn_split WHERE household_id = %s LIMIT 1",
                (households.a,),
            ).fetchone()
        assert split is not None
        with pytest.raises(errors.InsufficientPrivilege), scoped(urls.app, households.a) as conn:
            # Splits are append-only: even the category of one's own split cannot be changed.
            conn.execute(
                "UPDATE txn_split SET category_id = %s WHERE txn_id = %s", (b_cat, split[0])
            )


class TestIdentityTables:
    """F3/F4: household, membership and app_user are protected too."""

    def test_user_scope_sees_own_households_and_memberships_only(
        self, urls: Urls, households: Households
    ) -> None:
        user = ids(urls.admin, households.a)["user"]
        with scoped(urls.app, user=user) as conn:
            visible = [r[0] for r in conn.execute("SELECT id FROM household").fetchall()]
            assert visible == [households.a]
            assert one(conn, "SELECT count(*) FROM membership WHERE user_id <> %s", (user,)) == 0
            assert [r[0] for r in conn.execute("SELECT id FROM app_user").fetchall()] == [user]

    def test_household_scope_sees_its_members_only(
        self, urls: Urls, households: Households
    ) -> None:
        with psycopg.connect(urls.admin) as conn:
            members_a = one(
                conn, "SELECT count(*) FROM membership WHERE household_id = %s", (households.a,)
            )
        with scoped(urls.app, households.a) as conn:
            assert one(conn, "SELECT count(*) FROM household") == 1
            assert one(conn, "SELECT count(*) FROM app_user") == members_a

    def test_no_scope_sees_no_users(self, urls: Urls, households: Households) -> None:
        with scoped(urls.app) as conn:
            assert one(conn, "SELECT count(*) FROM app_user") == 0
            assert one(conn, "SELECT count(*) FROM household") == 0

    def test_a_member_cannot_change_another_users_row(
        self, urls: Urls, households: Households
    ) -> None:
        user = ids(urls.admin, households.a)["user"]
        with (
            pytest.raises(errors.InsufficientPrivilege),
            scoped(urls.app, households.a, user) as conn,
        ):
            conn.execute("UPDATE app_user SET email = 'x@example.invalid' WHERE id <> %s", (user,))
