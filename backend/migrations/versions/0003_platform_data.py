"""Platform data: reference keys, institution checks, fx_rate provenance, dg_fx grants (M0.5).

Revision ID: 0003_platform_data
Revises: 0001_core
Create Date: 2026-12-13

SQL in migrations/sql/0003_platform_data.up.sql and .down.sql (docs/specs/M0.5.md §3).
Builds on M0.4's 0002_identity (spec §10).
"""

from migrations.sqlfile import run_sql_file

revision = "0003_platform_data"
down_revision = "0002_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0003_platform_data.up.sql")


def downgrade() -> None:
    run_sql_file("0003_platform_data.down.sql")
