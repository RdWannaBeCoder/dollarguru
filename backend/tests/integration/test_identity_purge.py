"""`worker purge-auth` deletes only expired challenges and idempotency keys (M0.4 §5)."""

from __future__ import annotations

import psycopg
import pytest

from dollarguru.entrypoints import worker
from support.db import Urls, one


def test_purge_removes_only_expired_rows(urls: Urls, monkeypatch: pytest.MonkeyPatch) -> None:
    with psycopg.connect(urls.admin, autocommit=True) as conn:
        conn.execute("DELETE FROM auth_challenge")
        conn.execute(
            "INSERT INTO auth_challenge (id, purpose, challenge_hash, created_at, expires_at) "
            "VALUES (gen_random_uuid(), 'apple_sign_in', sha256('one'), "
            "        now() - interval '2 hours', now() - interval '1 hour'), "
            "       (gen_random_uuid(), 'apple_sign_in', sha256('two'), "
            "        now(), now() + interval '5 minutes')"
        )
    monkeypatch.setenv("DG_DATABASE_URL", urls.app)
    monkeypatch.setenv("DG_DATABASE_URL_AUTH", urls.auth)
    assert worker.main(["purge-auth"]) == 0
    with psycopg.connect(urls.admin) as conn:
        assert one(conn, "SELECT count(*) FROM auth_challenge") == 1
        assert (
            one(conn, "SELECT count(*) FROM auth_challenge WHERE challenge_hash = sha256('two')")
            == 1
        )


def test_purge_needs_the_auth_url(monkeypatch: pytest.MonkeyPatch, urls: Urls) -> None:
    monkeypatch.setenv("DG_DATABASE_URL", urls.app)
    monkeypatch.delenv("DG_DATABASE_URL_AUTH", raising=False)
    with pytest.raises(RuntimeError, match="DG_DATABASE_URL_AUTH"):
        worker.main(["purge-auth"])
