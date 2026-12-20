"""INV-01 (F8), append-only grants (F9), email_route (F12) and role rights (spec §4.1)."""

from __future__ import annotations

import hashlib
import uuid

import psycopg
import pytest
from psycopg import errors

from support.db import Households, Urls, ids, one, scoped


def _new_txn(conn: psycopg.Connection, hh: uuid.UUID, account: uuid.UUID, amount: int) -> uuid.UUID:
    txn = uuid.uuid4()
    conn.execute(
        "INSERT INTO txn (id, household_id, account_id, posted_on, amount_minor, currency, "
        "description_raw, dedupe_key, source, source_ref, observed_at) VALUES (%s, %s, %s, "
        "'2026-12-01', %s, 'CAD', 'Test purchase', %s, 'manual', NULL, now())",
        (txn, hh, account, amount, f"test:{txn}"),
    )
    conn.execute(
        "INSERT INTO txn_annotation (txn_id, version, household_id, author) "
        "VALUES (%s, 1, %s, 'user:test')",
        (txn, hh),
    )
    return txn


def _system_category(conn: psycopg.Connection) -> uuid.UUID:
    value = one(conn, "SELECT id FROM category WHERE household_id IS NULL ORDER BY id LIMIT 1")
    assert isinstance(value, uuid.UUID)
    return value


def _split(
    conn: psycopg.Connection, txn: uuid.UUID, hh: uuid.UUID, line: int, cat: uuid.UUID, amount: int
) -> None:
    conn.execute(
        "INSERT INTO txn_split (txn_id, version, line, household_id, category_id, amount_minor) "
        "VALUES (%s, 1, %s, %s, %s, %s)",
        (txn, line, hh, cat, amount),
    )


class TestInv01SplitsSumToAmount:
    def test_balanced_splits_commit(self, urls: Urls, households: Households) -> None:
        account = ids(urls.admin, households.a)["account"]
        with scoped(urls.app, households.a) as conn:
            cat = _system_category(conn)
            txn = _new_txn(conn, households.a, account, -10_000)
            _split(conn, txn, households.a, 1, cat, -6_001)  # unbalanced until the next line
            _split(conn, txn, households.a, 2, cat, -3_999)

    def test_unbalanced_splits_fail_at_commit(self, urls: Urls, households: Households) -> None:
        account = ids(urls.admin, households.a)["account"]
        with (
            pytest.raises(errors.CheckViolation, match="INV-01"),
            scoped(urls.app, households.a) as conn,
        ):
            cat = _system_category(conn)
            txn = _new_txn(conn, households.a, account, -10_000)
            _split(conn, txn, households.a, 1, cat, -9_999)


class TestAppendOnly:
    @pytest.mark.parametrize(
        "table", ["raw_record", "txn_annotation", "txn_split", "balance_observation", "audit_log"]
    )
    def test_app_cannot_update_or_delete(
        self, urls: Urls, households: Households, table: str
    ) -> None:
        for stmt in (
            f"UPDATE {table} SET household_id = household_id",
            f"DELETE FROM {table}",
        ):
            with (
                pytest.raises(errors.InsufficientPrivilege),
                scoped(urls.app, households.a) as conn,
            ):
                conn.execute(stmt)  # type: ignore[arg-type]

    def test_audit_log_refuses_changes_even_from_the_owner(
        self, urls: Urls, households: Households
    ) -> None:
        with (
            pytest.raises(errors.InsufficientPrivilege, match="append-only"),
            psycopg.connect(urls.admin) as conn,
        ):
            conn.execute("DELETE FROM audit_log")
        with (
            pytest.raises(errors.InsufficientPrivilege, match="append-only"),
            psycopg.connect(urls.admin) as conn,
        ):
            conn.execute("TRUNCATE audit_log")


class TestRoles:
    def test_app_cannot_run_ddl_or_write_reference_data(self, urls: Urls) -> None:
        with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.app) as conn:
            conn.execute("CREATE TABLE sneaky (id int)")
        with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.app) as conn:
            conn.execute("INSERT INTO currency VALUES ('XTS', 2)")
        with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.app) as conn:
            conn.execute("UPDATE fx_rate SET rate = rate")

    def test_only_the_backup_role_bypasses_rls(self, urls: Urls) -> None:
        with psycopg.connect(urls.admin) as conn:
            rows = conn.execute(
                "SELECT rolname, rolbypassrls, rolsuper FROM pg_roles WHERE rolname LIKE 'dg\\_%'"
            ).fetchall()
        assert {r[0] for r in rows} == {
            "dg_owner",
            "dg_app",
            "dg_dispatcher",
            "dg_auth",
            "dg_fx",
            "dg_queue",
            "dg_backup",
            "dg_ops",
            "dg_jobctl",
            "dg_cred",
            "dg_sched",
            "dg_compact",
        }
        assert not any(superuser for _, _, superuser in rows)
        # M0.6: pg_dump needs to see every household, so dg_backup is the one exception.
        assert {name for name, bypass, _ in rows if bypass} == {"dg_backup"}

    def test_dispatcher_sees_only_the_outbox(self, urls: Urls, households: Households) -> None:
        with psycopg.connect(urls.dispatcher) as conn:
            assert int(str(one(conn, "SELECT count(*) FROM outbox_event"))) >= 2  # both households
        with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.dispatcher) as conn:
            conn.execute("SELECT count(*) FROM txn")
        with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.dispatcher) as conn:
            conn.execute("UPDATE outbox_event SET payload = '{}'")


class TestEmailRoute:
    def _route(self, urls: Urls, hh: uuid.UUID, **overrides: object) -> None:
        i = ids(urls.admin, hh)
        row: dict[str, object] = {
            "id": uuid.uuid4(),
            "household_id": hh,
            "person_id": i["person"],
            "consent_id": i["consent"],
            "connection_id": i["connection"],
            "kind": "forwarding",
            "address_token_hash": hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
            "folder": None,
            "status": "pending_verification",
            "revoked_at": None,
        }
        row.update(overrides)
        cols = ", ".join(row)
        marks = ", ".join(["%s"] * len(row))
        with scoped(urls.app, hh) as conn:
            conn.execute(f"INSERT INTO email_route ({cols}) VALUES ({marks})", tuple(row.values()))  # type: ignore[arg-type]

    def test_forwarding_route(self, urls: Urls, households: Households) -> None:
        self._route(urls, households.a)

    def test_imap_route_needs_a_folder_and_no_token(
        self, urls: Urls, households: Households
    ) -> None:
        self._route(
            urls, households.a, kind="imap_pull", address_token_hash=None, folder="Bank alerts"
        )
        with pytest.raises(errors.CheckViolation):
            self._route(urls, households.a, kind="imap_pull", address_token_hash=None)
        with pytest.raises(errors.CheckViolation):
            self._route(urls, households.a, kind="imap_pull", folder="INBOX")

    def test_forwarding_route_needs_a_token(self, urls: Urls, households: Households) -> None:
        with pytest.raises(errors.CheckViolation):
            self._route(urls, households.a, address_token_hash=None)

    def test_revoked_needs_revoked_at(self, urls: Urls, households: Households) -> None:
        with pytest.raises(errors.CheckViolation):
            self._route(urls, households.a, status="revoked")

    def test_person_of_another_household_is_refused(
        self, urls: Urls, households: Households
    ) -> None:
        other = ids(urls.admin, households.b)["person"]
        with pytest.raises(errors.ForeignKeyViolation):
            self._route(urls, households.a, person_id=other)
