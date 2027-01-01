"""Budgets (M1.9).

Revision ID: 0015_budgets
Revises: 0014_investments
Create Date: 2027-01-01

SQL in migrations/sql/0015_budgets.up.sql and .down.sql (docs/specs/M1.9.md §6).
"""

from migrations.sqlfile import run_sql_file

revision = "0015_budgets"
down_revision = "0014_investments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0015_budgets.up.sql")


def downgrade() -> None:
    run_sql_file("0015_budgets.down.sql")
