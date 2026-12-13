"""Identity: sessions, devices, passkeys, challenges, consent and owner rules (M0.4).

Revision ID: 0002_identity
Revises: 0001_core
Create Date: 2026-12-13

SQL in migrations/sql/0002_identity.up.sql and 0002_identity.down.sql
(docs/specs/M0.4.md §4.3, §4.4).
"""

from migrations.sqlfile import run_sql_file

revision = "0002_identity"
down_revision = "0001_core"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0002_identity.up.sql")


def downgrade() -> None:
    run_sql_file("0002_identity.down.sql")
