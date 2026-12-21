#!/usr/bin/env bash
# The CI `stack` job (docs/specs/M0.6.md §7), also runnable on a Mac or Linux box with Docker:
# throwaway vault + identity, deploy, seed Rivera, readyz, backup, drill, a broken deploy that
# must roll back, stop/up (secrets wiped and re-unlocked), restore. Cleans up after itself.
#   IMAGE=... OPS_IMAGE=... infra/scripts/e2e.sh     (or BUILD=local)
set -euo pipefail
export HOST=ci DG_ENV_TEST=1 DG_NO_TAILNET=1
export DG_CI_ROOT="${DG_CI_ROOT:-$(mktemp -d)}"
export DG_TEST_IDENTITY_FILE="$DG_CI_ROOT/identity"
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
S="$DG_REPO/infra/scripts"
# This test uses the real project names (dollarguru-prod) and its cleanup runs `down -v`, so on
# a machine that hosts the real stack it would delete the production database. Refuse there.
if docker volume inspect dollarguru-prod_pgdata >/dev/null 2>&1; then
  die "this machine runs the real DollarGuru stack (volume dollarguru-prod_pgdata); the stack test would delete it. Run it on another machine or in CI"
fi
step() { printf '\n######## %s\n' "$*" >&2; }
cleanup() {
  [[ "${KEEP:-}" == 1 ]] && return
  docker compose -p dollarguru-drill -f "$INFRA/compose.drill.yaml" down -v >/dev/null 2>&1 || true
  DG_IMAGE=x DG_OPS_IMAGE=x DG_DATA_DIR="$DG_CI_ROOT/data" DG_BACKUP_DIR="$DG_CI_ROOT/backup" \
    docker compose -p dollarguru-prod -f "$INFRA/compose.prod.yaml" --profile ops down -v >/dev/null 2>&1 || true
  rm -rf "$DG_CI_ROOT" 2>/dev/null || sudo rm -rf "$DG_CI_ROOT"
}
trap cleanup EXIT
load_profile
resolve_images
GOOD="$NEW_IMAGE"; GOOD_OPS="$NEW_OPS_IMAGE"; unset BUILD

step "vault init"
init_out="$(IMAGE="$GOOD" OPS_IMAGE="$GOOD_OPS" "$S/secrets.sh" init)"
grep -q "recovery kit" <<<"$init_out"
IMAGE="$GOOD" OPS_IMAGE="$GOOD_OPS" "$S/secrets.sh" check

step "first deploy"
IMAGE="$GOOD" OPS_IMAGE="$GOOD_OPS" "$S/deploy.sh"
load_profile
"$S/e2e-seed.sh"
prod exec -T api python -c "import urllib.request,json; r=json.load(urllib.request.urlopen('http://127.0.0.1:8000/readyz')); assert r['status']=='ready', r"
prod exec -T worker python -m dollarguru.entrypoints.worker health
[[ -z "$(docker ps --filter label=com.docker.compose.project=dollarguru-prod --format '{{.Ports}}' | grep -- '->' || true)" ]] \
  || { echo "a prod container publishes a host port" >&2; exit 1; }

step "statement import through the real worker (M1.3 §3.10)"
# Household A of the seeded Rivera data; the api container seals the upload (it has no key), the
# worker container parses it and syncs the commit from the queue.
HH="$(docker run --rm --network none -v "$DG_REPO/seed:/repo/seed:ro" --entrypoint python "$DG_IMAGE" -c \
  'import uuid,yaml; d=yaml.safe_load(open("/repo/seed/rivera_household.yaml")); print(uuid.uuid5(uuid.UUID(d["meta"]["id_namespace"]), "household:"+d["household"]["key"]))')"
e2e_import() { prod exec -T api python - "$@" <"$INFRA/tests/e2e_import.py"; }
wait_for() {  # wait_for <expected> <cmd...>: poll up to 60 s
  local want="$1" got=""; shift
  for _ in $(seq 60); do got="$("$@")"; [[ "$got" == "$want" ]] && return 0; sleep 1; done
  echo "waited for $want, last saw $got" >&2; return 1
}
BATCH="$(e2e_import upload "$HH")"
for _ in $(seq 60); do
  st="$(e2e_import status "$HH" "$BATCH")"; [[ "$st" == parsing ]] || break; sleep 1
done
[[ "$st" == needs_input || "$st" == ready ]] || { echo "import ended $st" >&2; exit 1; }
[[ "$(e2e_import commit "$HH" "$BATCH")" == committed ]]
wait_for 3 e2e_import count "$HH" "$BATCH"

step "backup + drill"
"$S/backup.sh" --tag manual
"$S/backup.sh" --if-due      # already done today: must be a no-op
"$S/drill.sh"

step "broken deploy rolls back"
docker build -q --build-arg BASE="$GOOD" -t dollarguru-e2e:broken "$INFRA/tests/broken-image" >/dev/null
if IMAGE=dollarguru-e2e:broken OPS_IMAGE="$GOOD_OPS" "$S/deploy.sh"; then
  echo "the broken deploy did not fail" >&2; exit 1
fi
load_profile
[[ "$DG_IMAGE" == "$GOOD" ]] || { echo "current image is $DG_IMAGE" >&2; exit 1; }
[[ "$(db_revision)" == "$(sed -n 3p "$STATE_DIR/current")" ]]
prod exec -T api python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/readyz')"

step "stop wipes secrets, up re-unlocks"
"$S/prod.sh" stop
docker run --rm --user 0 --network none -v dollarguru-prod_dg-secrets:/s "$GOOD" \
  sh -c '[ -z "$(ls -A /s)" ]' || { echo "secrets survived prod-stop" >&2; exit 1; }
"$S/prod.sh" up

step "restore into prod"
"$S/restore.sh" --yes
"$S/prod.sh" status
step "e2e passed"
