"""Who in the household sees an account (M1.12).

Revision ID: 0016_sharing
Revises: 0015_budgets
Create Date: 2027-01-02

SQL in migrations/sql/0016_sharing.up.sql and .down.sql (docs/specs/M1.12.md §7).
"""

from alembic import op
from migrations.sqlfile import run_sql_file
from psycopg.errors import Diagnostic

revision = "0016_sharing"
down_revision = "0015_budgets"
branch_labels = None
depends_on = None


def _say(notice: Diagnostic) -> None:
    print(notice.message_primary)  # noqa: T201 - whoever runs the upgrade should read it


def upgrade() -> None:
    """Says how many private accounts became Shared because nobody could have opened them."""
    connection = op.get_bind().connection.driver_connection
    if connection is None:
        raise RuntimeError("no database connection")
    connection.add_notice_handler(_say)
    try:
        run_sql_file("0016_sharing.up.sql")
    finally:
        connection.remove_notice_handler(_say)


def downgrade() -> None:
    run_sql_file("0016_sharing.down.sql")
