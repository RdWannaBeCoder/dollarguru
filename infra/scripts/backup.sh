#!/usr/bin/env bash
# One backup of the prod stack (docs/specs/M0.6.md §4.7): a dump and its manifest from one
# snapshot (dg-dump inside the Postgres container), then restic to the primary repo and, when
# configured, the offsite S3 copy. Every run is an ops_run row and a heartbeat ping.
#   backup.sh [--tag nightly|pre-deploy|manual] [--if-due]
#   backup.sh copy | check [--read-data 5%] | status
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
load_profile
tag=manual; if_due=0
case "${1:-}" in
  copy) unlock_vault; ops copy; exit ;;
  check) shift; unlock_vault; ops check "$@"; exit ;;
  status) unlock_vault; ops status; exit ;;
esac
while [[ $# -gt 0 ]]; do
  case "$1" in
    --tag) tag="$2"; shift 2 ;;
    --if-due) if_due=1; tag=nightly; shift ;;
    *) die "unknown option $1" ;;
  esac
done
[[ -n "$DG_IMAGE" ]] || die "nothing deployed yet"
ensure_backup_dir
unlock_vault
if [[ $if_due == 1 ]] && ! ops backup-due; then
  say "today's backup already succeeded"; exit 0
fi
run_id="$(ops record-start backup --detail "{\"tag\": \"$tag\"}")"
[[ -n "$run_id" ]] || die "could not record the backup run"
if ! prod exec -T -u 0 postgres dg-dump; then
  ops record-finish "$run_id" failed --kind backup --detail '{"error": "dg-dump failed"}' || true
  notify "Backup FAILED: the database dump did not complete"
  exit 1
fi
# The vault file is ciphertext; it goes in over stdin so the ops container needs no host folder.
if ! ops backup --run-id "$run_id" --tag "$tag" < "$DG_DATA_DIR/vault/secrets.age"; then
  notify "Backup FAILED (or the offsite copy failed): see make prod-logs / ops status"
  exit 1
fi
say "backup ok ($tag)"
