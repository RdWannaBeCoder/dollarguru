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
