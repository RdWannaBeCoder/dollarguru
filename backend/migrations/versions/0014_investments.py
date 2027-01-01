"""Bank investment accounts (M1.4).

Revision ID: 0014_investments
Revises: 0013_ledger_edits
Create Date: 2027-01-01

SQL in migrations/sql/0014_investments.up.sql and .down.sql (docs/specs/M1.4.md §5).
"""

from migrations.sqlfile import run_sql_file

revision = "0014_investments"
down_revision = "0013_ledger_edits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0014_investments.up.sql")


def downgrade() -> None:
    run_sql_file("0014_investments.down.sql")
