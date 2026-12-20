# shellcheck shell=bash
# Shared helpers for the host scripts (docs/specs/M0.6.md §4.9, §4.10). Sourced, not run.
#
# Every script works the same on macOS and Linux; only `read_identity` and `notify` differ.
# The vault identity is only ever piped from the Keychain / systemd credential into a container's
# stdin. It is never stored in a variable that is exported, written to a file, or put in argv.

set -euo pipefail

DG_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
INFRA="$DG_REPO/infra"
KEYCHAIN_SERVICE="ca.dollarguru.vault"
KEYCHAIN_ACCOUNT="dollarguru"
LINUX_CRED="/etc/dollarguru/vault-identity.cred"

die() { printf 'dollarguru: %s\n' "$*" >&2; exit 1; }
say() { printf '==> %s\n' "$*" >&2; }

# The host profile: HOST=mac|macmini|vm (make passes it; `make host-setup` remembers it).
load_profile() {
  local host="${HOST:-}"
  if [[ -z "$host" && -f "$DG_REPO/.dg-host" ]]; then host="$(cat "$DG_REPO/.dg-host")"; fi
  [[ -n "$host" ]] || die "set HOST=<profile> (infra/hosts/<profile>.env), e.g. make host-setup HOST=mac"
  local profile="$INFRA/hosts/$host.env"
  [[ -f "$profile" ]] || die "no host profile $profile"
  set -a
  # shellcheck disable=SC1090
  . "$profile"
  # A git-ignored local override for machine-specific values (tailnet name, Apple ids, paths).
  if [[ -f "$INFRA/hosts/$host.local.env" ]]; then
    # shellcheck disable=SC1090
    . "$INFRA/hosts/$host.local.env"
  fi
  set +a
  export HOST="$host"
  : "${DG_DATA_DIR:?DG_DATA_DIR missing from the host profile}"
  : "${DG_BACKUP_DIR:?DG_BACKUP_DIR missing from the host profile}"
  DG_DATA_DIR="${DG_DATA_DIR/#\~/$HOME}"
  DG_BACKUP_DIR="${DG_BACKUP_DIR/#\~/$HOME}"
  export DG_DATA_DIR DG_BACKUP_DIR
  STATE_DIR="$DG_DATA_DIR/deploy"
  # The deployed images (digests), written by deploy.sh.
  if [[ -z "${DG_IMAGE:-}" && -f "$STATE_DIR/current" ]]; then
    DG_IMAGE="$(sed -n 1p "$STATE_DIR/current")"
    DG_OPS_IMAGE="$(sed -n 2p "$STATE_DIR/current")"
  fi
  export DG_IMAGE="${DG_IMAGE:-}" DG_OPS_IMAGE="${DG_OPS_IMAGE:-}"
}

prod() { docker compose -p dollarguru-prod -f "$INFRA/compose.prod.yaml" "$@"; }
drill_compose() { docker compose -p dollarguru-drill -f "$INFRA/compose.drill.yaml" "$@"; }

# Run a one-off ops command in the prod project.
ops() {
  [[ -n "$DG_OPS_IMAGE" ]] || die "no ops image: deploy first (make prod-deploy)"
  prod --profile ops run --rm -T --no-deps ops python -m dollarguru.entrypoints.ops "$@"
}

# The vault identity on stdout, for a pipe. macOS: Keychain. Linux: systemd credential (TPM2) or
# the root-only tmpfs file from `make secrets-unlock`. CI only: a throwaway identity file.
read_identity() {
  if [[ -n "${DG_TEST_IDENTITY_FILE:-}" ]]; then
    [[ "${DG_ENV_TEST:-}" == "1" ]] || die "DG_TEST_IDENTITY_FILE is for the CI stack test only"
    cat "$DG_TEST_IDENTITY_FILE"
  elif [[ "$(uname -s)" == "Darwin" ]]; then
    security find-generic-password -s "$KEYCHAIN_SERVICE" -a "$KEYCHAIN_ACCOUNT" -w \
      || die "no vault identity in the Keychain (run make secrets-init or secrets-import)"
  elif [[ -n "${CREDENTIALS_DIRECTORY:-}" && -r "$CREDENTIALS_DIRECTORY/vault-identity" ]]; then
    cat "$CREDENTIALS_DIRECTORY/vault-identity"
  elif [[ -r "$LINUX_CRED" ]] || sudo -n test -r "$LINUX_CRED" 2>/dev/null; then
    sudo systemd-creds decrypt --name=vault-identity "$LINUX_CRED" -
  elif [[ -r /run/dollarguru/vault-identity ]]; then
    cat /run/dollarguru/vault-identity
  else
    die "no vault identity (make secrets-import, or make secrets-unlock after a reboot)"
  fi
}

# Store a new identity (read from stdin) where read_identity finds it.
store_identity() {
  local ident
  IFS= read -r ident
  if [[ -n "${DG_TEST_IDENTITY_FILE:-}" ]]; then
    [[ "${DG_ENV_TEST:-}" == "1" ]] || die "DG_TEST_IDENTITY_FILE is for the CI stack test only"
    (umask 077 && printf '%s\n' "$ident" > "$DG_TEST_IDENTITY_FILE")
  elif [[ "$(uname -s)" == "Darwin" ]]; then
    # `security -i` reads the command from stdin, so the identity never appears in argv.
    printf 'add-generic-password -U -s %s -a %s -T /usr/bin/security -w %s\n' \
      "$KEYCHAIN_SERVICE" "$KEYCHAIN_ACCOUNT" "$ident" | security -i >/dev/null
  else
    sudo install -d -m 0700 /etc/dollarguru
    printf '%s\n' "$ident" | sudo systemd-creds encrypt --name=vault-identity - "$LINUX_CRED"
  fi
}

# The backup folder belongs to the ops container's user (uid 10001). Docker Desktop on macOS
# maps ownership itself; on Linux the folder is chowned once (it holds only restic ciphertext).
ensure_backup_dir() {
  # Create it once; after the chown below the host user can no longer chmod it (Linux).
  [[ -d "$DG_BACKUP_DIR" ]] || install -d -m 0700 "$DG_BACKUP_DIR"
  if [[ "$(uname -s)" == "Linux" && "$(stat -c %u "$DG_BACKUP_DIR")" != "10001" ]]; then
    if [[ "$(id -u)" == 0 ]]; then chown 10001:10001 "$DG_BACKUP_DIR"
    else sudo chown 10001:10001 "$DG_BACKUP_DIR"; fi
  fi
}

# A subshell: read_identity calls die (exit 1) when there is none, which must not end the caller.
has_identity() { (read_identity) >/dev/null 2>&1; }

# ------------------------------------------------------------------------------ images
DG_REGISTRY="${DG_REGISTRY:-ghcr.io/rdwannabecoder}"
DG_GITHUB_REPO="RdWannaBeCoder/dollarguru"

# Sets NEW_IMAGE and NEW_OPS_IMAGE: explicit IMAGE/OPS_IMAGE, or by DG_IMAGE_SOURCE (host profile,
# default local; BUILD=local also forces it):
#   local     built on this machine from a clean checkout, so the host runs exactly the code you
#             pulled and trusts no registry. CI builds and scans the same Dockerfile on every PR.
#   registry  GHCR images (CHANNEL=main), pinned by digest and attestation-checked. Needs CI to
#             publish them, which is off: GitHub attestations need a public or organization repo
#             (decided 2026-12-14, docs/runbooks/mac-server-setup.md).
resolve_images() {
  local source="${DG_IMAGE_SOURCE:-local}"
  [[ "${BUILD:-}" == "local" ]] && source=local
  if [[ -n "${IMAGE:-}" ]]; then
    NEW_IMAGE="$IMAGE"
    NEW_OPS_IMAGE="${OPS_IMAGE:?OPS_IMAGE must be given with IMAGE}"
  elif [[ "$source" == "local" ]]; then
    build_local_images
  elif [[ "$source" == "registry" ]]; then
    local channel="${CHANNEL:-main}" name ref digest
    for name in dollarguru dollarguru-ops; do
      ref="$DG_REGISTRY/$name:$channel"
      say "pulling $ref"
      docker pull -q "$ref" >/dev/null || die "cannot pull $ref (docker login ghcr.io)"
      digest="$(docker image inspect -f '{{index .RepoDigests 0}}' "$ref")"
      verify_attestation "$digest"
      if [[ "$name" == dollarguru ]]; then NEW_IMAGE="$digest"; else NEW_OPS_IMAGE="$digest"; fi
    done
  else
    die "DG_IMAGE_SOURCE must be local or registry, not '$source'"
  fi
  export NEW_IMAGE NEW_OPS_IMAGE
}

# A production image must match a commit: refuse uncommitted or untracked changes (ignored files
# such as mac.local.env do not count). Test stacks (DG_ENV_TEST=1) build whatever is checked out.
require_clean_checkout() {
  [[ "${DG_ENV_TEST:-}" == "1" ]] && return 0
  git -C "$DG_REPO" rev-parse --git-dir >/dev/null 2>&1 || die "$DG_REPO is not a git checkout"
  [[ -z "$(git -C "$DG_REPO" status --porcelain)" ]] \
    || die "uncommitted changes in $DG_REPO (git status); commit or stash them, then deploy again"
}

build_local_images() {
  require_clean_checkout
  local commit branch target id
  commit="$(git -C "$DG_REPO" rev-parse HEAD 2>/dev/null || echo unknown)"
  branch="$(git -C "$DG_REPO" rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown)"
  say "building images from $branch @ ${commit:0:12} (a few minutes the first time)"
  [[ "$branch" == main || "${DG_ENV_TEST:-}" == "1" ]] || say "note: $branch is not main"
  for target in app ops; do
    say "building the $target image"
    # shellcheck disable=SC2086 # DG_BUILD_ARGS is a word list on purpose (proxy settings)
    docker build ${DG_BUILD_ARGS:-} --target "$target" --build-arg GIT_COMMIT="$commit" \
      -t "dollarguru-$target:local" "$DG_REPO" >&2
    id="$(docker image inspect -f '{{.Id}}' "dollarguru-$target:local")"
    docker tag "dollarguru-$target:local" "dollarguru-$target:local-${id:7:12}"
    if [[ "$target" == app ]]; then NEW_IMAGE="dollarguru-app:local-${id:7:12}"
    else NEW_OPS_IMAGE="dollarguru-ops:local-${id:7:12}"; fi
  done
}

# The image must carry a GitHub build-provenance attestation from this repository's CI.
verify_attestation() {
  command -v gh >/dev/null || die "the GitHub CLI (gh) is needed to verify image attestations"
  gh attestation verify "oci://$1" --repo "$DG_GITHUB_REPO" >/dev/null \
    || die "image $1 has no valid build attestation from $DG_GITHUB_REPO; refusing to deploy it"
}

# A one-off container that may write the vault file (init, set, rekey...). No network.
vault_cli() {
  local image="${DG_IMAGE:-${NEW_IMAGE:-}}"
  [[ -n "$image" ]] || die "no image yet: deploy first (make prod-deploy) or pass IMAGE=... OPS_IMAGE=..."
  install -d -m 0700 "$DG_DATA_DIR/vault"
  docker run --rm -i --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges:true --user "$(id -u):$(id -g)" \
    -v "$DG_DATA_DIR/vault:/vault" \
    -v "$INFRA/secrets-manifest.yaml:/etc/dollarguru/secrets-manifest.yaml:ro" \
    "$image" python -m dollarguru.entrypoints.vault "$@"
}

# Refuse to start a Postgres image on a data volume from another major version. Postgres cannot
# open an older major's files, so the container would crash-loop (and a rollback keeps the new
# postgres image, so it would fail too). A major upgrade is a backup + restore instead
# (docs/runbooks/backup-and-restore.md, "Upgrading Postgres to a new major version").
# Layouts: images up to 17 keep PG_VERSION at the volume root; 18+ keep it in <major>/docker.
check_pg_major() {
  docker volume inspect dollarguru-prod_pgdata >/dev/null 2>&1 || return 0
  local image have want
  image="$(prod config --images 2>/dev/null)" || die "compose.prod.yaml does not render"
  image="$(grep -m1 '^postgres:' <<<"$image")" || die "no postgres image in compose.prod.yaml"
  read -r have want < <(docker run --rm --network none --entrypoint sh \
    -v dollarguru-prod_pgdata:/v:ro "$image" \
    -c 'v=$(cat /v/PG_VERSION /v/*/docker/PG_VERSION 2>/dev/null | head -n1); echo "${v:-none} $PG_MAJOR"') \
    || die "could not read the Postgres data volume"
  [[ "$have" == none || "$have" == "$want" ]] && return 0
  die "the prod database is Postgres $have but compose.prod.yaml now runs Postgres $want. Nothing was changed. Upgrade with a backup + restore: docs/runbooks/backup-and-restore.md (Upgrading Postgres to a new major version)"
}

# Alembic revision of the prod database ("" if none yet).
db_revision() {
  prod exec -T -u postgres postgres psql -d dollarguru -Atqc \
    "SELECT version_num FROM alembic_version" 2>/dev/null || true
}

vault_running() { [[ -n "$(prod ps -q vault 2>/dev/null)" ]]; }
unlocked() { prod exec -T vault test -f /run/dg-secrets/.unlocked 2>/dev/null; }

# Start the vault holder and unlock it (identity over stdin). Idempotent.
unlock_vault() {
  [[ -f "$DG_DATA_DIR/vault/secrets.age" ]] || die "no vault at $DG_DATA_DIR/vault (make secrets-init)"
  prod up -d --no-deps vault
  if unlocked && [[ "${1:-}" != "--force" ]]; then return 0; fi
  say "unlocking the vault into RAM"
  read_identity | prod exec -T vault python -m dollarguru.entrypoints.vault unlock \
    --vault /vault/secrets.age --manifest /etc/dollarguru/secrets-manifest.yaml \
    --out /run/dg-secrets >/dev/null
}

# A desktop notification (macOS) or a journal line (Linux). Never includes secrets or data.
notify() {
  local msg="$1"
  if [[ "$(uname -s)" == "Darwin" ]]; then
    osascript -e "display notification \"${msg//\"/}\" with title \"DollarGuru\"" >/dev/null 2>&1 || true
  else
    logger -t dollarguru -- "$msg" 2>/dev/null || true
  fi
  printf 'dollarguru: %s\n' "$msg" >&2
}

# The Tailscale sidecar logs in once with the single-use ts_authkey and then keeps its node key in
# the tsstate volume. With neither it restart-loops and the phone cannot reach the API, so refuse
# to start instead. Needs the vault unlocked.
check_tailnet_login() {
  [[ -n "$(profiles)" ]] || return 0
  if prod exec -T vault test -s /run/dg-secrets/tailscale/ts_authkey; then return 0; fi
  if docker volume inspect dollarguru-prod_tsstate >/dev/null 2>&1 \
    && docker run --rm --network none --read-only --cap-drop ALL --user 0 --entrypoint sh \
      -v dollarguru-prod_tsstate:/s:ro "$DG_IMAGE" -c 'grep -q _current-profile /s/tailscaled.state' \
      2>/dev/null; then
    return 0
  fi
  die "the tailnet node has never logged in and the vault has no ts_authkey: run make secrets-set NAME=ts_authkey (docs/runbooks/mac-server-setup.md step 8), then this again"
}

profiles() {
  # The tailnet sidecar runs everywhere except the CI stack test.
  if [[ "${DG_NO_TAILNET:-}" == "1" ]]; then echo ""; else echo "--profile tailnet"; fi
}
