"""Run a migration's SQL file on Alembic's connection.

The SQL goes to psycopg directly, not through SQLAlchemy `text()`, because `text()` would read
`:MI` in a to_char() format as a bind parameter. psycopg executes a parameterless query as-is,
including several statements and `%` in format() calls.
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

SQL_DIR = Path(__file__).resolve().parent / "sql"


def run_sql_file(name: str) -> None:
    sql = (SQL_DIR / name).read_text(encoding="utf-8")
    dbapi = op.get_bind().connection.dbapi_connection
    if dbapi is None:  # pragma: no cover - only in offline mode, which we do not use
        raise RuntimeError("migrations need a live connection")
    with dbapi.cursor() as cur:
        cur.execute(sql)  # pyright: ignore[reportArgumentType] - a literal file, no params
