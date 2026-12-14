"""Ops run records for backups, drills, deploys and scheduler catch-up (M0.6).

Revision ID: 0005_ops
Revises: 0004_procrastinate
Create Date: 2026-12-13

See docs/specs/M0.6.md §4.5.
"""

from migrations.sqlfile import run_sql_file

revision = "0005_ops"
down_revision = "0004_procrastinate"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0005_ops.up.sql")


def downgrade() -> None:
    run_sql_file("0005_ops.down.sql")
