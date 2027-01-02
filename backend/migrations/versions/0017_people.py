"""Joining and leaving a household (M1.12).

Revision ID: 0017_people
Revises: 0016_sharing
Create Date: 2027-01-02

SQL in migrations/sql/0017_people.up.sql and .down.sql (docs/specs/M1.12.md §4, §7).
"""

from migrations.sqlfile import run_sql_file

revision = "0017_people"
down_revision = "0016_sharing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0017_people.up.sql")


def downgrade() -> None:
    run_sql_file("0017_people.down.sql")
