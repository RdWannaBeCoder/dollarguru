"""Web console shell (M0.8): operator grants, passkey step-up and the read-only dg_ops role.

Revision ID: 0005_console
Revises: 0004_procrastinate
Create Date: 2026-12-13

If M0.6's 0005_ops merges first, rename this to 0006_console and re-point down_revision
(docs/specs/M0.8.md §9).
"""

from migrations.sqlfile import run_sql_file

revision = "0005_console"
down_revision = "0004_procrastinate"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0005_console.up.sql")


def downgrade() -> None:
    run_sql_file("0005_console.down.sql")
