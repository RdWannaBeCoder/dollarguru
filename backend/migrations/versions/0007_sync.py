"""Change log and cursor epoch behind GET /v1/sync (M0.7).

Revision ID: 0007_sync
Revises: 0006_console
Create Date: 2026-12-13

SQL in migrations/sql/0007_sync.up.sql and .down.sql (docs/specs/M0.7.md §3). Built in parallel
with M0.6 (0005_ops) and M0.8 (0006_console), which merged first.
"""

from migrations.sqlfile import run_sql_file

revision = "0007_sync"
down_revision = "0006_console"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0007_sync.up.sql")


def downgrade() -> None:
    run_sql_file("0007_sync.down.sql")
