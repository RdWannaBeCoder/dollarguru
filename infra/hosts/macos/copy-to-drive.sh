#!/usr/bin/env bash
# launchd (ca.dollarguru.backup-copy) on any volume mount: if the configured drive is present,
# copy the local restic repository to it (restic ciphertext; the drive needs no encryption key).
source "$(dirname "$0")/../../scripts/lib.sh"
load_profile
[[ -n "${DG_BACKUP_DRIVE:-}" && -d "/Volumes/$DG_BACKUP_DRIVE" ]] || exit 0
dest="/Volumes/$DG_BACKUP_DRIVE/DollarGuru"
mkdir -p "$dest"
# rsync of the repo is safe: restic files are immutable once written; --delete mirrors prunes.
if rsync -a --delete "$DG_BACKUP_DIR/restic/" "$dest/restic/"; then
  notify "Backup copied to $DG_BACKUP_DRIVE"
else
  notify "Backup copy to $DG_BACKUP_DRIVE FAILED"; exit 1
fi
