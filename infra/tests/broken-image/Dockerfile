# CI stack test only (docs/specs/M0.6.md §7): an image that migrates the schema forward and then
# cannot serve, so `deploy.sh` must downgrade the schema and bring the previous image back.
ARG BASE=dollarguru-app:local
FROM ${BASE}
USER 0:0
RUN cat > /app/backend/migrations/versions/9999_e2e_broken.py <<'PY'
"""E2E only: a reversible migration on top of head, so the rollback must downgrade it."""
from alembic import op

revision = "9999_e2e_broken"
down_revision = "@HEAD@"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE TABLE e2e_rollback_probe (id int PRIMARY KEY)")


def downgrade() -> None:
    op.execute("DROP TABLE e2e_rollback_probe")
PY
RUN head="$(python -c 'from dollarguru.db.schema import HEAD_REVISION as h; print(h)')" \
 && sed -i "s/@HEAD@/$head/" /app/backend/migrations/versions/9999_e2e_broken.py
# The API can no longer import, so /readyz never answers.
RUN rm /app/.venv/lib/python3.14/site-packages/dollarguru/entrypoints/api.py
USER 10001:10001
