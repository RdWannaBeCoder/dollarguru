#!/usr/bin/env bash
# Day-to-day control of the production stack (docs/specs/M0.6.md §4.9, §4.10).
#   prod.sh up        unlock the vault, start everything (after login or a reboot)
#   prod.sh stop      scheduler side first, Postgres last, then the vault (secrets leave RAM)
#   prod.sh status    containers and the last ops runs
#   prod.sh logs [SERVICE...]
#   CONFIRM=wipe prod.sh wipe   remove the stack and its data from this host (backups kept)
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
load_profile
cmd="${1:-}"; shift || true
case "$cmd" in
  up)
    [[ -n "$DG_IMAGE" ]] || die "nothing deployed yet (make prod-deploy)"
    check_pg_major
    unlock_vault
    check_tailnet_login
    # shellcheck disable=SC2046
    prod $(profiles) up -d --wait --wait-timeout 300
    say "stack up ($DG_IMAGE)"
    ;;
  stop)
    prod --profile tailnet stop tailscale worker dispatcher api
    prod stop postgres
    prod stop vault
    say "stack stopped; secrets are out of RAM"
    ;;
  status)
    prod --profile tailnet ps
    if unlocked; then ops status; fi
    ;;
  logs) prod --profile tailnet logs --tail=200 "$@" ;;
  wipe)
    # Removes the stack, its volumes (database, blobs, tailnet state) and DG_DATA_DIR. Backups in
    # DG_BACKUP_DIR and offsite are kept. For a host that has been migrated away from.
    [[ "${CONFIRM:-}" == "wipe" ]] || die "this deletes the database on this host: rerun with CONFIRM=wipe"
    DG_IMAGE="${DG_IMAGE:-none}" DG_OPS_IMAGE="${DG_OPS_IMAGE:-none}" prod --profile tailnet --profile ops down -v
    rm -rf "${DG_DATA_DIR:?}/vault" "${DG_DATA_DIR:?}/deploy"
    say "wiped; backups in $DG_BACKUP_DIR are untouched"
    ;;
  *) sed -n '2,7p' "$0" >&2; exit 2 ;;
esac
