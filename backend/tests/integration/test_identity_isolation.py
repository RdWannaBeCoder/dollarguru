"""Two-user isolation for the login-scoped tables and the narrow dg_auth role (M0.4 §4.3, §4.4).

The household tables keep their two-household test in test_rls.py; sessions, devices, passkeys
and idempotency keys belong to a login, so the same checks run with two users instead.
"""

from __future__ import annotations

import hashlib
import os
import uuid
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg import errors

from support.db import Households, Urls, one, scoped

USER_SCOPED_TABLES = ["auth_device", "auth_session", "idempotency_key", "webauthn_credential"]
NOW = datetime(2026, 12, 13, 15, tzinfo=UTC)


def _rand(n: int = 32) -> bytes:
    return os.urandom(n)


def _seed_user(admin: str) -> uuid.UUID:
    """A user with one row in every login-scoped table (as the superuser, bypassing RLS)."""
    user, device, session = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with psycopg.connect(admin) as conn, conn.transaction():
        conn.execute("INSERT INTO app_user (id, apple_sub) VALUES (%s, %s)", (user, f"iso-{user}"))
        conn.execute(
            "INSERT INTO auth_device (id, user_id, key_id, public_key, key_kind, name, platform, "
            "created_at, last_seen_at) VALUES (%s, %s, %s, %s, 'production', 'p', 'iOS', %s, %s)",
            (device, user, _rand(), b"pk", NOW, NOW),
        )
        conn.execute(
            "INSERT INTO auth_session (id, user_id, kind, device_id, family_id, access_hash, "
            "access_expires_at, refresh_hash, refresh_expires_at, absolute_expires_at, created_at, "
            "last_seen_at) VALUES (%s, %s, 'app', %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                session,
                user,
                device,
                session,
                _rand(),
                NOW + timedelta(minutes=15),
                _rand(),
                NOW + timedelta(days=30),
                NOW + timedelta(days=180),
                NOW,
                NOW,
            ),
        )
        conn.execute(
            "INSERT INTO webauthn_credential (id, user_id, credential_id, public_key, name, "
            "created_at) VALUES (%s, %s, %s, %s, 'key', %s)",
            (uuid.uuid4(), user, _rand(16), b"cose", NOW),
        )
        conn.execute(
            "INSERT INTO idempotency_key (user_id, key, request_hash, status_code, response, "
            "created_at, expires_at) VALUES (%s, %s, %s, 201, '{}', %s, %s)",
            (user, f"key-{user}", hashlib.sha256(b"x").digest(), NOW, NOW + timedelta(days=1)),
        )
    return user


@pytest.fixture(scope="module")
def two_users(urls: Urls) -> tuple[uuid.UUID, uuid.UUID]:
    return _seed_user(urls.admin), _seed_user(urls.admin)


@pytest.mark.parametrize("table", USER_SCOPED_TABLES)
def test_two_user_isolation(urls: Urls, two_users: tuple[uuid.UUID, uuid.UUID], table: str) -> None:
    a, b = two_users
    with scoped(urls.app, user=a) as conn:
        assert one(conn, f"SELECT count(*) FROM {table} WHERE user_id = %s", (a,)) == 1
        assert one(conn, f"SELECT count(*) FROM {table} WHERE user_id <> %s", (a,)) == 0
    with scoped(urls.app) as conn:
        assert one(conn, f"SELECT count(*) FROM {table}") == 0
    for stmt in (
        f"UPDATE {table} SET user_id = user_id WHERE user_id = %s",
        f"DELETE FROM {table} WHERE user_id = %s",
    ):
        try:
            with scoped(urls.app, user=a) as conn:
                assert conn.execute(stmt, (b,)).rowcount == 0  # type: ignore[arg-type]
        except errors.InsufficientPrivilege:
            pass
    copy = (
        f"INSERT INTO {table} SELECT (jsonb_populate_record(NULL::{table}, to_jsonb(x) || "
        f"jsonb_build_object('user_id', %s::text))).* FROM {table} x WHERE user_id = %s LIMIT 1"
    )
    with (
        pytest.raises((errors.InsufficientPrivilege, errors.UniqueViolation)),
        scoped(urls.app, user=a) as conn,
    ):
        conn.execute(copy, (str(b), a))  # type: ignore[arg-type]


def test_a_household_scope_alone_sees_no_sessions(
    urls: Urls, two_users: tuple[uuid.UUID, uuid.UUID], households: Households
) -> None:
    with scoped(urls.app, households.a) as conn:
        for table in USER_SCOPED_TABLES:
            assert one(conn, f"SELECT count(*) FROM {table}") == 0


def test_app_role_has_no_rights_on_challenges(urls: Urls) -> None:
    for stmt in ("SELECT count(*) FROM auth_challenge", "DELETE FROM auth_challenge"):
        with pytest.raises(errors.InsufficientPrivilege), scoped(urls.app) as conn:
            conn.execute(stmt)  # type: ignore[arg-type]


class TestAuthRole:
    """dg_auth answers sign-in questions only: narrow columns, no financial tables."""

    @pytest.mark.parametrize(
        "table",
        [
            "account",
            "txn",
            "raw_record",
            "person",
            "consent",
            "household",
            "connection",
            "audit_log",
            "outbox_event",
            "email_route",
        ],
    )
    def test_no_access_to_household_data(self, urls: Urls, table: str) -> None:
        with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.auth) as conn:
            conn.execute(f"SELECT 1 FROM {table} LIMIT 1")  # type: ignore[arg-type]

    def test_user_columns_are_limited(self, urls: Urls) -> None:
        with psycopg.connect(urls.auth) as conn:
            conn.execute("SELECT id, apple_sub, disabled_at FROM app_user LIMIT 1")
        with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.auth) as conn:
            conn.execute("SELECT email FROM app_user LIMIT 1")

    def test_cannot_write_sessions_or_users(
        self, urls: Urls, two_users: tuple[uuid.UUID, uuid.UUID]
    ) -> None:
        a, _ = two_users
        for stmt, params in (
            ("UPDATE auth_session SET revoked_at = now() WHERE user_id = %s", (a,)),
            ("UPDATE app_user SET disabled_at = now() WHERE id = %s", (a,)),
            ("DELETE FROM auth_session WHERE user_id = %s", (a,)),
            ("INSERT INTO app_user (id, apple_sub) VALUES (%s, 'x')", (uuid.uuid4(),)),
        ):
            with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(urls.auth) as conn:
                conn.execute(stmt, params)  # type: ignore[arg-type]

    def test_role_cannot_bypass_rls(self, urls: Urls) -> None:
        with psycopg.connect(urls.admin) as conn:
            row = conn.execute(
                "SELECT rolbypassrls, rolsuper FROM pg_roles WHERE rolname = 'dg_auth'"
            ).fetchone()
        assert row == (False, False)
