# Vendored SQL

`procrastinate-<version>-schema.sql` is Procrastinate's own schema (`procrastinate/sql/schema.sql`
from the released wheel), copied byte for byte so migration `0004_procrastinate` never changes
after it ships. Procrastinate is MIT-licensed; its licence is in `PROCRASTINATE-LICENSE`.

A test (`test_vendored_procrastinate_schema_matches_installed`) fails when the installed
Procrastinate differs from the vendored version. Upgrading Procrastinate therefore means a new
migration that applies the upstream files in `procrastinate/sql/migrations/` for the versions in
between, plus a bump of the pinned version in `backend/pyproject.toml`.
