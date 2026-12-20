#!/usr/bin/env bash
# Create or update the DollarGuru database roles (roles.sql) from the passwords in /run/secrets.
# Idempotent. Runs inside the postgres container as the OS user postgres:
#   - once when the data volume is first created (init/10-dollarguru.sh, with --no-grant), and
#   - before every migration (infra/scripts/deploy.sh), so a role that a newer release adds
#     (M1.1: dg_cred, dg_sched, dg_compact) also exists on a server an older release created.
set -euo pipefail
ROLES_SQL="${DG_ROLES_SQL:-/docker-entrypoint-initdb.d/roles.sql.in}"
ROLES=(owner app dispatcher auth fx queue backup ops jobctl cred sched compact)
secret() { tr -d '\n' < "/run/secrets/dg_$1_password"; }
args=()
for r in "${ROLES[@]}"; do
  args+=(-c "SET dg.${r}_password = '$(secret "$r")'")
done
psql -X -q -v ON_ERROR_STOP=1 --username "${POSTGRES_USER:-postgres}" --dbname postgres \
  "${args[@]}" -f "$ROLES_SQL"
if [[ "${1:-}" != "--no-grant" ]]; then
  logins=()
  for r in "${ROLES[@]}"; do [[ $r == owner ]] || logins+=("dg_$r"); done
  psql -X -q -v ON_ERROR_STOP=1 --username "${POSTGRES_USER:-postgres}" --dbname postgres \
    -c "GRANT CONNECT ON DATABASE dollarguru TO $(IFS=,; echo "${logins[*]}")"
fi
