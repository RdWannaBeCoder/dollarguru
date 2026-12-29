"""Link sessions keep why an attempt ended: Plaid ids and step codes (M1.3 follow-up).

Revision ID: 0011_link_diagnostics
Revises: 0010_plaid
Create Date: 2026-12-29

SQL in migrations/sql/0011_link_diagnostics.up.sql and .down.sql (docs/specs/M1.3.md §15).
"""

from migrations.sqlfile import run_sql_file

revision = "0011_link_diagnostics"
down_revision = "0010_plaid"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0011_link_diagnostics.up.sql")


def downgrade() -> None:
    run_sql_file("0011_link_diagnostics.down.sql")
