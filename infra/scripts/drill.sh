#!/usr/bin/env bash
# Monthly restore drill (docs/specs/M0.6.md §4.8). Restores a snapshot (offsite S3 when
# configured, else the primary repo) into the isolated `dollarguru-drill` project, runs every
# drill check, records the result in prod's ops_run, pings the drill heartbeat, tears down.
#   drill.sh [--from primary|offsite] [--snapshot ID|latest] [--if-due]
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
load_profile
source_repo=primary; [[ -n "${DG_BACKUP_OFFSITE_REPO:-}" ]] && source_repo=offsite
snapshot=latest; if_due=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --from) source_repo="$2"; shift 2 ;;
    --snapshot) snapshot="$2"; shift 2 ;;
    --if-due) if_due=1; shift ;;
    *) die "unknown option $1" ;;
  esac
done
[[ -n "$DG_IMAGE" ]] || die "nothing deployed yet"
unlock_vault
if [[ $if_due == 1 && -f "$STATE_DIR/last-drill" ]] && [[ "$(cat "$STATE_DIR/last-drill")" == "$(date +%Y-%m)" ]]; then
  say "this month's drill already passed"; exit 0
fi

clear_restore() {
  prod --profile ops run --rm --no-deps -T --entrypoint sh ops -c 'rm -rf /restore/* /restore/.[!.]*' \
    >/dev/null 2>&1 || true
}
cleanup() { drill_compose down -v --remove-orphans >/dev/null 2>&1 || true; clear_restore; }
trap cleanup EXIT
drill_compose down -v --remove-orphans >/dev/null 2>&1 || true

say "fetching snapshot $snapshot from the $source_repo repository"
fail() {
  ops record drill failed --detail "{\"source\": \"$source_repo\", \"error\": \"$1\"}" >/dev/null 2>&1 || ops ping drill --fail || true
  notify "Restore drill FAILED: $1"
  exit 1
}
ops fetch --to /restore --from "$source_repo" --snapshot "$snapshot" || fail "fetch from the $source_repo repository failed"

drill_compose up -d vault
read_identity | drill_compose exec -T vault python -m dollarguru.entrypoints.vault unlock \
  --vault /restore/stage/meta/vault/secrets.age --manifest /etc/dollarguru/secrets-manifest.yaml \
  --out /run/dg-secrets >/dev/null || fail "the recovery-kit identity does not open the backed-up vault"
drill_compose up -d --wait postgres || fail "drill Postgres did not start"
drill_compose exec -T -u postgres postgres dg-restore /restore/work/dollarguru/db.dump || fail "pg_restore failed"
drill_compose run --rm -T migrate >/dev/null || fail "alembic upgrade on the restored database failed"
report="$(drill_compose run --rm -T ops python -m dollarguru.entrypoints.ops drill-checks \
  --manifest /restore/stage/meta/manifest.json)" && ok=1 || ok=0
printf '%s\n' "$report"
compact="$(printf '%s' "$report" | tr -d '\n')"
if [[ $ok == 1 ]]; then
  ops record drill ok --detail "$compact" >/dev/null
  date +%Y-%m > "$STATE_DIR/last-drill"
  say "drill passed ($source_repo, $snapshot)"
else
  ops record drill failed --detail "$compact" >/dev/null || true
  notify "Restore drill FAILED: see make drill output"
  exit 1
fi
