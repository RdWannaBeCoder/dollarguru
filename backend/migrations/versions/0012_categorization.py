"""Transfers, rules and automatic categories (M1.8).

Revision ID: 0012_categorization
Revises: 0011_link_diagnostics
Create Date: 2026-12-30

SQL in migrations/sql/0012_categorization.up.sql and .down.sql (docs/specs/M1.8.md §5).
"""

from migrations.sqlfile import run_sql_file

revision = "0012_categorization"
down_revision = "0011_link_diagnostics"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0012_categorization.up.sql")


def downgrade() -> None:
    run_sql_file("0012_categorization.down.sql")
