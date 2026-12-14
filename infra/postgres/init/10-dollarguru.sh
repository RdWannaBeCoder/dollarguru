#!/usr/bin/env bash
# Runs once when the Compose Postgres volume is first created (docker-entrypoint-initdb.d).
# Creates the DollarGuru roles and a database owned by dg_owner. Passwords come from
# Compose secrets mounted under /run/secrets, never from the repo.
set -euo pipefail
secret() { tr -d '\n' < "/run/secrets/$1"; }
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -c "SET dg.owner_password = '$(secret dg_owner_password)'" \
  -c "SET dg.app_password = '$(secret dg_app_password)'" \
  -c "SET dg.dispatcher_password = '$(secret dg_dispatcher_password)'" \
  -c "SET dg.auth_password = '$(secret dg_auth_password)'" \
  -c "SET dg.fx_password = '$(secret dg_fx_password)'" \
  -c "SET dg.queue_password = '$(secret dg_queue_password)'" \
  -c "SET dg.backup_password = '$(secret dg_backup_password)'" \
  -c "SET dg.ops_password = '$(secret dg_ops_password)'" \
  -c "SET dg.jobctl_password = '$(secret dg_jobctl_password)'" \
  -f /docker-entrypoint-initdb.d/roles.sql.in \
  -c "CREATE DATABASE dollarguru OWNER dg_owner" \
  -c "REVOKE ALL ON DATABASE dollarguru FROM PUBLIC" \
  -c "GRANT CONNECT ON DATABASE dollarguru TO dg_app, dg_dispatcher, dg_auth, dg_fx, dg_queue, dg_backup, dg_ops, dg_jobctl"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname dollarguru \
  -c "REVOKE CREATE ON SCHEMA public FROM PUBLIC" \
  -c "ALTER SCHEMA public OWNER TO dg_owner"
