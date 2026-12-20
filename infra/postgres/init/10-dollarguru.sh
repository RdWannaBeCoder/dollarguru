#!/usr/bin/env bash
# Runs once when the Compose Postgres volume is first created (docker-entrypoint-initdb.d).
# Creates the DollarGuru roles (dg-roles, from roles.sh) and a database owned by dg_owner.
# Passwords come from Compose secrets mounted under /run/secrets, never from the repo.
set -euo pipefail
dg-roles --no-grant
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -c "CREATE DATABASE dollarguru OWNER dg_owner" \
  -c "REVOKE ALL ON DATABASE dollarguru FROM PUBLIC"
dg-roles
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname dollarguru \
  -c "REVOKE CREATE ON SCHEMA public FROM PUBLIC" \
  -c "ALTER SCHEMA public OWNER TO dg_owner"
