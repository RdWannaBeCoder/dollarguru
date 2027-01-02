"""Only background jobs may see accounts people keep private (docs/specs/M1.12.md §3.2).

`job_scope` and `scope_for` lift the person-level policies. Nothing that answers a person may
open them: not the API or the console, and no application code, which gets its session handed in.
"""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "dollarguru"
# Asking in SQL whether it is open, with app_full_view(), is fine anywhere.
NEEDLE = re.compile(r"\bjob_scope\b|\bscope_for\b|(?<!app_)full_view|\bjobs=True\b")
ALLOWED = {
    "db/session.py",  # defines them
    "contexts/platform/infrastructure/dispatcher.py",  # outbox consumers
    "contexts/connectivity/infrastructure/credentials.py",  # dg_cred, never on a request
    "entrypoints/cli.py",
    "entrypoints/connectivity.py",  # SqlWorkspace: refuses unless built with jobs=True
    "entrypoints/ledger.py",
    "entrypoints/ledger_tasks.py",
    "entrypoints/ops.py",
    "entrypoints/plaid_cli.py",
    "entrypoints/worker.py",
}


def _users() -> set[str]:
    return {
        p.relative_to(SRC).as_posix()
        for p in SRC.rglob("*.py")
        if NEEDLE.search(p.read_text(encoding="utf-8"))
    }


def test_only_jobs_open_the_full_view() -> None:
    users = _users()
    assert users - ALLOWED == set()
    assert "db/session.py" in users  # the scan still sees it
    assert not any(u.startswith("entrypoints/http/") for u in users)


def test_the_api_builds_a_workspace_without_it() -> None:
    api = (SRC / "entrypoints" / "api.py").read_text(encoding="utf-8")
    assert "SqlWorkspace(" in api
    assert "entrypoints/api.py" not in _users()
