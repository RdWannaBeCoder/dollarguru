"""Statement import and manual entry: documents, extractions, import batches (M1.2).

Revision ID: 0009_import
Revises: 0008_connectivity
Create Date: 2026-12-20

SQL in migrations/sql/0009_import.up.sql and .down.sql (docs/specs/M1.2.md §5).
"""

from migrations.sqlfile import run_sql_file

revision = "0009_import"
down_revision = "0008_connectivity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0009_import.up.sql")


def downgrade() -> None:
    run_sql_file("0009_import.down.sql")
