"""Edits, rules and review (M1.8, PR 2).

Revision ID: 0013_ledger_edits
Revises: 0012_categorization
Create Date: 2026-12-30

SQL in migrations/sql/0013_ledger_edits.up.sql and .down.sql (docs/specs/M1.8.md §15).
"""

from migrations.sqlfile import run_sql_file

revision = "0013_ledger_edits"
down_revision = "0012_categorization"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0013_ledger_edits.up.sql")


def downgrade() -> None:
    run_sql_file("0013_ledger_edits.down.sql")
