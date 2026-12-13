"""Procrastinate job queue schema (vendored, pinned 3.12.0) and its grants (M0.5).

Revision ID: 0004_procrastinate
Revises: 0003_platform_data
Create Date: 2026-12-13

See migrations/sql/vendor/README.md for how the vendored schema is kept honest and upgraded.
"""

from migrations.sqlfile import run_sql_file

revision = "0004_procrastinate"
down_revision = "0003_platform_data"
branch_labels = None
depends_on = None

PROCRASTINATE_VERSION = "3.12.0"


def upgrade() -> None:
    run_sql_file(f"vendor/procrastinate-{PROCRASTINATE_VERSION}-schema.sql")
    run_sql_file("0004_procrastinate.up.sql")


def downgrade() -> None:
    run_sql_file("0004_procrastinate.down.sql")
