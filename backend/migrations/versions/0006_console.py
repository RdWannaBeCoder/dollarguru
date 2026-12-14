"""Web console shell (M0.8): operator grants, passkey step-up and the read-only dg_ops role.

Revision ID: 0006_console
Revises: 0005_ops
Create Date: 2026-12-13

Follows M0.6's 0005_ops (docs/specs/M0.8.md §9).
"""

from migrations.sqlfile import run_sql_file

revision = "0006_console"
down_revision = "0005_ops"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0006_console.up.sql")


def downgrade() -> None:
    run_sql_file("0006_console.down.sql")
