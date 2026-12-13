#!/bin/sh
# Runs inside a fresh Postgres container (drill or new host): restores a dump made by dg-dump into
# the empty `dollarguru` database that the init script created with every role. As the
# superuser over the Unix socket; one transaction, so a failed restore leaves nothing behind.
# usage: dg-restore /restore/work/dollarguru/db.dump
set -eu
dump="$1"
test -s "$dump"
pg_restore --exit-on-error --single-transaction --no-password --username=postgres \
  --dbname=dollarguru "$dump"
# M0.7: a restored server must refuse the apps' old /v1/sync cursors (they would point into
# another cluster's transaction ids). A new cluster already changes the epoch through its
# system_identifier; rotating the row as well covers a restore into an existing cluster.
psql --no-password --username=postgres --dbname=dollarguru -v ON_ERROR_STOP=1 -qAt -c \
  "SELECT CASE WHEN to_regproc('sync_rotate_epoch') IS NOT NULL THEN sync_rotate_epoch()::text END" \
  >/dev/null
