"""The vendored Procrastinate schema stays identical to the installed library (spec §3)."""

from __future__ import annotations

from importlib import metadata, resources
from pathlib import Path

from dollarguru.contexts.platform.infrastructure import jobs

MIGRATIONS = Path(__file__).resolve().parents[3] / "migrations"
PINNED = "3.12.0"


def test_vendored_procrastinate_schema_matches_installed() -> None:
    assert metadata.version("procrastinate") == PINNED, (
        "Procrastinate was upgraded: add a migration with its upstream migration files, "
        "re-vendor the schema and update PINNED (backend/migrations/sql/vendor/README.md)"
    )
    vendored = (MIGRATIONS / "sql" / "vendor" / f"procrastinate-{PINNED}-schema.sql").read_text()
    installed = (resources.files("procrastinate") / "sql" / "schema.sql").read_text()
    assert vendored == installed
    assert (
        f'PROCRASTINATE_VERSION = "{PINNED}"'
        in (MIGRATIONS / "versions" / "0004_procrastinate.py").read_text()
    )


def test_defer_uses_the_vendored_function() -> None:
    schema = (MIGRATIONS / "sql" / "vendor" / f"procrastinate-{PINNED}-schema.sql").read_text()
    assert "CREATE FUNCTION procrastinate_defer_jobs_v2(" in schema
    assert "procrastinate_defer_jobs_v2" in str(jobs._DEFER)
