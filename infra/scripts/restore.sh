#!/usr/bin/env bash
# Restore a backup INTO PROD (docs/runbooks/backup-and-restore.md): disaster recovery or the
# last step of a host migration. Replaces the prod database and blobs.
#   restore.sh [--snapshot ID|latest] [--from primary|offsite] [--source-host NAME] [--yes]
# Order: fetch the snapshot first (so "latest" means the latest BEFORE this restore), take a
# pre-restore backup of whatever is there now, then replace, run the drill checks, migrate, start.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
load_profile
snapshot=latest; source_repo=primary; source_host=""; yes=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --snapshot) snapshot="$2"; shift 2 ;;
    --from) source_repo="$2"; shift 2 ;;
    --source-host) source_host="$2"; shift 2 ;;
    --yes) yes=1; shift ;;
    *) die "unknown option $1" ;;
  esac
done
if [[ -z "$DG_IMAGE" ]]; then
  resolve_images
  export DG_IMAGE="$NEW_IMAGE" DG_OPS_IMAGE="$NEW_OPS_IMAGE"
fi
if [[ $yes == 0 ]]; then
  read -r -p "This REPLACES the prod database and blobs with snapshot '$snapshot'. Type restore: " answer
  [[ "$answer" == restore ]] || die "cancelled"
fi
install -d -m 0700 "$DG_DATA_DIR" "$STATE_DIR"
ensure_backup_dir
unlock_vault
say "fetching snapshot $snapshot ($source_repo${source_host:+, host $source_host})"
ops fetch --to /restore --from "$source_repo" --snapshot "$snapshot" ${source_host:+--source-host "$source_host"}

if [[ -n "$(prod ps -q --status running postgres)" && -n "$(db_revision)" ]]; then
  say "pre-restore backup of the current database"
  "$DG_REPO/infra/scripts/backup.sh" --tag pre-restore || die "pre-restore backup failed; nothing changed"
fi
prod --profile tailnet stop tailscale api worker dispatcher >/dev/null 2>&1 || true
prod stop postgres >/dev/null 2>&1 || true
prod rm -f postgres >/dev/null
docker volume rm dollarguru-prod_pgdata >/dev/null 2>&1 || true
prod up -d --wait postgres
prod exec -T -u postgres postgres dg-restore /restore/work/dollarguru/db.dump
say "restoring blobs"
prod --profile ops run --rm --no-deps -T -v dollarguru-prod_blobs:/blobs-rw --entrypoint sh ops -c \
  'find /blobs-rw -mindepth 1 -delete; if [ -d /restore/blobs ]; then cp -a /restore/blobs/. /blobs-rw/; fi'
say "checking the restored database against the backup manifest"
ops drill-checks --manifest /restore/stage/meta/manifest.json \
  || say "WARNING: drill checks reported problems (expected only if this image is newer than the backup)"
# The backup that made this snapshot was still "running" when it was dumped; it did finish
# (this snapshot exists). Anything else that was running is marked failed.
prod exec -T -u postgres postgres psql -X -q -d dollarguru -c \
  "UPDATE ops_run SET finished_at = greatest(now(), started_at),
     status = CASE WHEN kind = 'backup' THEN 'ok' ELSE 'failed' END,
     detail = detail || '{\"note\": \"closed by restore: in progress when the snapshot was taken\"}'
   WHERE status = 'running'" >/dev/null
prod run --rm --no-deps -T migrate
# Record the deploy before starting the rest: the data is in place now. If the start fails (on a
# new host usually the tailnet login: the restored vault holds the old, already used ts_authkey),
# `make secrets-set NAME=ts_authkey` and `make prod-up` can then finish without a redeploy.
printf '%s\n%s\n%s\n' "$DG_IMAGE" "$DG_OPS_IMAGE" "$(db_revision)" > "$STATE_DIR/current"
# shellcheck disable=SC2046
prod $(profiles) up -d --wait --wait-timeout 180 \
  || die "data restored, but the stack did not come up. On a new host: new Tailscale auth key (make secrets-set NAME=ts_authkey), then make prod-up. Logs: make prod-logs SVC=tailscale"
prod --profile ops run --rm --no-deps -T --entrypoint sh ops -c 'rm -rf /restore/* /restore/.[!.]*' >/dev/null 2>&1 || true
say "restored snapshot $snapshot; stack is up"
