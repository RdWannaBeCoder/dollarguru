"""Connectivity framework: keys, credentials, health, reviews, findings, notices (M1.1).

Revision ID: 0008_connectivity
Revises: 0007_sync
Create Date: 2026-12-20

SQL in migrations/sql/0008_connectivity.up.sql and .down.sql (docs/specs/M1.1.md §5).
"""

from migrations.sqlfile import run_sql_file

revision = "0008_connectivity"
down_revision = "0007_sync"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0008_connectivity.up.sql")


def downgrade() -> None:
    run_sql_file("0008_connectivity.down.sql")
