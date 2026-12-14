#!/usr/bin/env bash
# Move DollarGuru to another machine (docs/runbooks/host-migration.md).
#   OLD host:  migrate-host.sh export
#              final backup (+ offsite copy), stack stopped, prints the next steps.
#   NEW host:  migrate-host.sh import --source-host OLDNAME [--from primary|offsite]
#              identity from the recovery kit, vault from the backup, restore, start, checks.
# With --from primary, first copy the old host's $DG_BACKUP_DIR to this host's (a drive or
# rsync over the tailnet); with --from offsite, the S3 repository is read directly.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
load_profile
cmd="${1:-}"; shift || true
case "$cmd" in
  export)
    "$DG_REPO/infra/scripts/backup.sh" --tag final
    "$DG_REPO/infra/scripts/prod.sh" stop
    cat >&2 <<MSG
Final backup taken and the stack is stopped on $DG_HOST_NAME. Next:
  1. Copy $DG_BACKUP_DIR to the new host (or use --from offsite if the S3 copy is on).
  2. On the new host: make host-setup HOST=<profile> && make migrate-host-import SOURCE_HOST=$DG_HOST_NAME
  3. In the Tailscale admin console, remove this host's 'dollarguru' node so the new one takes the name.
  4. When the new host passes, run make host-disable here.
MSG
    ;;
  import)
    source_host=""; source_repo=primary
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --source-host) source_host="$2"; shift 2 ;;
        --from) source_repo="$2"; shift 2 ;;
        *) die "unknown option $1" ;;
      esac
    done
    [[ -n "$source_host" ]] || die "--source-host is the old host's DG_HOST_NAME"
    [[ ! -e "$DG_DATA_DIR/vault/secrets.age" ]] || die "this host already has a vault"
    has_identity || "$DG_REPO/infra/scripts/secrets.sh" import
    resolve_images
    install -d -m 0700 "$DG_DATA_DIR" "$DG_DATA_DIR/vault"
    ensure_backup_dir
    repo="/backup/restic"; net=none
    if [[ $source_repo == offsite ]]; then
      repo="${DG_BACKUP_OFFSITE_REPO:?set DG_BACKUP_OFFSITE_REPO in the host profile}"; net=bridge
    fi
    say "recovering the vault from the backup (restic password from the recovery kit)"
    {
      if [[ -t 0 ]]; then
        IFS= read -rs -p "restic password: " pw; echo >&2; printf '%s\n' "$pw"
        if [[ $source_repo == offsite ]]; then
          IFS= read -r -p "S3 access key id: " k; printf '%s\n' "$k"
          IFS= read -rs -p "S3 secret access key: " s; echo >&2; printf '%s\n' "$s"
        fi
        unset pw k s
      else cat; fi
    } | docker run --rm -i --network "$net" --read-only --tmpfs /tmp --cap-drop ALL \
        --security-opt no-new-privileges:true --user 10001:10001 \
        -e RESTIC_CACHE_DIR=/tmp/cache -e AWS_DEFAULT_REGION=ca-central-1 \
        -v "$DG_BACKUP_DIR:/backup:ro" \
        "$NEW_OPS_IMAGE" sh -c '
          IFS= read -r RESTIC_PASSWORD; export RESTIC_PASSWORD
          case "$1" in s3:*) IFS= read -r AWS_ACCESS_KEY_ID; IFS= read -r AWS_SECRET_ACCESS_KEY
                             export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY ;; esac
          restic -r "$1" restore latest --no-lock --host "$2" --include /stage/meta/vault --target /tmp/r -q >&2
          cat /tmp/r/stage/meta/vault/secrets.age' sh "$repo" "$source_host" \
      > "$DG_DATA_DIR/vault/secrets.age.new"
    chmod 0600 "$DG_DATA_DIR/vault/secrets.age.new"
    [[ -s "$DG_DATA_DIR/vault/secrets.age.new" ]] || die "could not read the vault from the backup"
    mv "$DG_DATA_DIR/vault/secrets.age.new" "$DG_DATA_DIR/vault/secrets.age"
    read_identity | vault_cli list --vault /vault/secrets.age >/dev/null \
      || die "the recovery-kit identity does not open the old host's vault"
    export DG_IMAGE="$NEW_IMAGE" DG_OPS_IMAGE="$NEW_OPS_IMAGE"
    "$DG_REPO/infra/scripts/restore.sh" --yes --from "$source_repo" --source-host "$source_host"
    say "migration restored. Log the Tailscale node in (docs/runbooks/host-migration.md), then make drill"
    ;;
  *) sed -n '2,8p' "$0" >&2; exit 2 ;;
esac
