#!/usr/bin/env bash
# Deploy, and roll back on failure (docs/specs/M0.6.md §4.9).
#   deploy.sh                      images built here from a clean checkout (DG_IMAGE_SOURCE=local,
#                                  the default), or GHCR images when the profile says registry
#   IMAGE=.. OPS_IMAGE=.. deploy.sh
#   deploy.sh --rollback           back to the previous images (schema downgraded first)
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
load_profile
mode=deploy
[[ "${1:-}" == "--rollback" ]] && mode=rollback

OLD_IMAGE="$DG_IMAGE"; OLD_OPS_IMAGE="$DG_OPS_IMAGE"
install -d -m 0700 "$DG_DATA_DIR" "$STATE_DIR"
[[ -f "$DG_DATA_DIR/vault/secrets.age" ]] || die "no vault (make secrets-init first)"

if [[ $mode == rollback ]]; then
  [[ -f "$STATE_DIR/previous" ]] || die "no previous deploy to roll back to"
  NEW_IMAGE="$(sed -n 1p "$STATE_DIR/previous")"
  NEW_OPS_IMAGE="$(sed -n 2p "$STATE_DIR/previous")"
  target_rev="$(sed -n 3p "$STATE_DIR/previous")"
else
  resolve_images
  target_rev=""
fi

# --- preflight
for dir in "$DG_DATA_DIR" "$(dirname "$DG_BACKUP_DIR")"; do
  free_kb="$(df -Pk "$dir" | awk 'NR==2 {print $4}')"
  (( free_kb > 2 * 1024 * 1024 )) || die "less than 2 GB free on $dir"
done
first=0; [[ -z "$OLD_IMAGE" ]] && first=1
if [[ $first == 1 && $mode == rollback ]]; then die "nothing deployed"; fi
check_pg_major
# A release may add database roles (M1.1 added dg_cred, dg_sched, dg_compact). Give the vault
# their generated passwords first (existing values are never changed), with the new image, which
# knows the new roles; the old one does not.
if [[ $mode == deploy && $first == 0 ]]; then
  read_identity | DG_IMAGE="$NEW_IMAGE" vault_cli add-missing --vault /vault/secrets.age
fi
# The tailnet node must be able to log in. On a first deploy the vault runs on the new image.
if [[ $first == 1 ]]; then export DG_IMAGE="$NEW_IMAGE" DG_OPS_IMAGE="$NEW_OPS_IMAGE"; fi
unlock_vault
check_tailnet_login
export DG_IMAGE="$OLD_IMAGE" DG_OPS_IMAGE="$OLD_OPS_IMAGE"

record() { # status detail-json; best effort, the deploy result does not depend on it
  ops record deploy "$1" --detail "$2" >/dev/null 2>&1 || say "(could not record the deploy run)"
}
detail() { printf '{"image": "%s", "from": "%s", "mode": "%s", "step": "%s"}' "$NEW_IMAGE" "${OLD_IMAGE:-none}" "$mode" "$1"; }

if [[ $first == 0 ]]; then
  # The vault and backup run on the images currently deployed.
  unlock_vault
  if [[ -n "$(prod ps -q --status running postgres)" ]]; then
    say "pre-deploy backup"
    "$DG_REPO/infra/scripts/backup.sh" --tag pre-deploy || die "pre-deploy backup failed; nothing changed"
  fi
fi
old_rev="$(db_revision)"

# --- switch
say "deploying $NEW_IMAGE"
prod stop worker dispatcher >/dev/null 2>&1 || true
if [[ $mode == rollback && -n "$target_rev" && "$old_rev" != "$target_rev" ]]; then
  say "downgrading the schema $old_rev -> $target_rev with the current image"
  prod run --rm --no-deps -T migrate alembic -c /app/backend/alembic.ini downgrade "$target_rev" \
    || die "schema downgrade failed; the stack is stopped. Restore with: make restore SNAPSHOT=latest"
fi
export DG_IMAGE="$NEW_IMAGE" DG_OPS_IMAGE="$NEW_OPS_IMAGE"
unlock_vault --force
ok=1
prod up -d --wait postgres || ok=0
# Create any role this release adds and reset every role's password from the vault (idempotent).
[[ $ok == 1 ]] && { prod exec -T -u postgres postgres dg-roles || ok=0; }
[[ $ok == 1 ]] && { prod run --rm --no-deps -T migrate || ok=0; }
if [[ $ok == 1 ]]; then
  # shellcheck disable=SC2046
  prod $(profiles) up -d --wait --wait-timeout 180 || ok=0
fi
if [[ $ok == 1 ]]; then
  new_rev="$(db_revision)"
  if [[ $first == 0 ]]; then printf '%s\n%s\n%s\n' "$OLD_IMAGE" "$OLD_OPS_IMAGE" "$old_rev" > "$STATE_DIR/previous"; fi
  printf '%s\n%s\n%s\n' "$NEW_IMAGE" "$NEW_OPS_IMAGE" "$new_rev" > "$STATE_DIR/current"
  record ok "$(detail finished)"
  say "deployed $NEW_IMAGE (schema $new_rev)"
  exit 0
fi

# --- failure: put the old images back
notify "Deploy FAILED; rolling back"
record failed "$(detail health)"
if [[ $first == 1 ]]; then
  prod stop api worker dispatcher >/dev/null 2>&1 || true
  die "first deploy failed; see make prod-logs"
fi
prod stop api worker dispatcher >/dev/null 2>&1 || true
now_rev="$(db_revision)"
if [[ -n "$old_rev" && "$now_rev" != "$old_rev" ]]; then
  say "downgrading the schema $now_rev -> $old_rev"
  if ! prod run --rm --no-deps -T migrate alembic -c /app/backend/alembic.ini downgrade "$old_rev"; then
    die "downgrade failed; the stack is stopped. Restore the pre-deploy backup: make restore SNAPSHOT=latest"
  fi
fi
export DG_IMAGE="$OLD_IMAGE" DG_OPS_IMAGE="$OLD_OPS_IMAGE"
unlock_vault
# shellcheck disable=SC2046
prod $(profiles) up -d --wait --wait-timeout 180 || die "the previous images did not come back healthy either"
die "deploy of $NEW_IMAGE failed; rolled back to $OLD_IMAGE (healthy)"
