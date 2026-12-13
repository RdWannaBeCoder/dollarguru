"""Core schema: Phase 0-1 tables, RLS, audit chain, outbox, email routes (M0.3).

Revision ID: 0001_core
Revises:
Create Date: 2026-12-13

SQL in migrations/sql/0001_core.up.sql and 0001_core.down.sql (fixes F1-F13 of
docs/specs/M0.3.md applied to docs/schema/001_core.sql).
"""

from alembic import op
from migrations.sqlfile import run_sql_file

revision = "0001_core"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0001_core.up.sql")
    # alembic_version exists by now; /readyz reads it as the app role.
    op.execute("GRANT SELECT ON alembic_version TO dg_app")


def downgrade() -> None:
    op.execute("REVOKE ALL ON alembic_version FROM dg_app")
    run_sql_file("0001_core.down.sql")
