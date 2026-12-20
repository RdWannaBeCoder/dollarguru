"""Plaid: link sessions, the Item count, link roles, provider removals (M1.3).

Revision ID: 0010_plaid
Revises: 0009_import
Create Date: 2026-12-20

SQL in migrations/sql/0010_plaid.up.sql and .down.sql (docs/specs/M1.3.md §5).
"""

from migrations.sqlfile import run_sql_file

revision = "0010_plaid"
down_revision = "0009_import"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0010_plaid.up.sql")


def downgrade() -> None:
    run_sql_file("0010_plaid.down.sql")
