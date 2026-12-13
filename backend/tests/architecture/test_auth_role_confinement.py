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
