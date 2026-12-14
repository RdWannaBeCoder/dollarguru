#!/bin/sh
# Runs inside the prod Postgres container (`docker compose exec -T -u 0 postgres dg-dump`), so
# pg_dump always matches the server version. Writes /work/dollarguru/{db.dump,manifest.raw.json}
# from ONE snapshot: the manifest's row counts and audit heads describe exactly what was dumped.
# The dg_backup password is read from this container's secrets file, never passed in argv.
set -eu
out=/work/dollarguru
rm -rf "$out"
mkdir -p "$out"
chmod 0755 "$out"
PGPASSWORD="$(cat /run/secrets/dg_backup_password)"
export PGPASSWORD PGHOST=127.0.0.1 PGUSER=dg_backup PGDATABASE=dollarguru
psql -X -q -v ON_ERROR_STOP=1 -t -A <<SQL
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL row_security = off;
SELECT pg_export_snapshot() AS snap \gset
\setenv DG_SNAPSHOT :snap
\! pg_dump --format=custom --no-password --snapshot="\$DG_SNAPSHOT" --file=$out/db.dump
\o $out/manifest.raw.json
\i /etc/dollarguru/manifest.sql
\o
COMMIT;
SQL
chmod 0644 "$out/db.dump" "$out/manifest.raw.json"
test -s "$out/db.dump"
test -s "$out/manifest.raw.json"
