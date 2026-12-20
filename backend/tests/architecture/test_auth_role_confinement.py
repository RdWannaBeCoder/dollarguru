"""The dg_auth connection is reachable only from the process wiring (M0.4 §2.3).

dg_auth reads every user's sessions and credentials (RLS `USING (true)`), so only the code that
builds a process may open it or construct SqlAuthLookup. Services get it through IdentityDeps.
"""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "dollarguru"
NEEDLE = re.compile(r"\bauth_url\b|\bSqlAuthLookup\b|DG_DATABASE_URL_AUTH")
ALLOWED = {
    "db/settings.py",  # reads the env var
    "contexts/identity/infrastructure/auth_lookup.py",  # defines SqlAuthLookup
    "entrypoints/api.py",
    "entrypoints/worker.py",
    "entrypoints/cli.py",
    "entrypoints/http/wiring.py",
}


def test_only_process_wiring_touches_the_auth_role() -> None:
    users = {
        p.relative_to(SRC).as_posix()
        for p in SRC.rglob("*.py")
        if NEEDLE.search(p.read_text(encoding="utf-8"))
    }
    assert users - ALLOWED == set()
    assert "contexts/identity/infrastructure/auth_lookup.py" in users  # the scan still sees it


# M1.1 §3.3: dg_cred reads and writes provider credentials. Only process wiring opens it, and
# only the credential store (handed a dg_cred pool) runs SQL on connection_credential.
CRED_NEEDLE = re.compile(r"\bcred_url\b|DG_DATABASE_URL_CRED|\bcredential_store\(")
CRED_ALLOWED = {
    "db/settings.py",
    "entrypoints/connectivity.py",
    "entrypoints/worker.py",
}
CRED_TABLE = re.compile(r"\bconnection_credential\b")
CRED_TABLE_ALLOWED = {"contexts/connectivity/infrastructure/credentials.py"}


def test_only_process_wiring_opens_the_credential_role() -> None:
    users = {
        p.relative_to(SRC).as_posix()
        for p in SRC.rglob("*.py")
        if CRED_NEEDLE.search(p.read_text(encoding="utf-8"))
    }
    assert users - CRED_ALLOWED == set()
    assert "entrypoints/worker.py" in users


def test_only_the_credential_store_queries_credentials() -> None:
    users = {
        p.relative_to(SRC).as_posix()
        for p in SRC.rglob("*.py")
        if CRED_TABLE.search(p.read_text(encoding="utf-8"))
    }
    assert users - CRED_TABLE_ALLOWED == set()
    assert "contexts/connectivity/infrastructure/credentials.py" in users
