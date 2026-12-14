# Runbook · Backups, restores and the drill

Design: `docs/specs/M0.6.md` §4.7–4.8. Commands run from `~/src/dollarguru`.

## What is protected, and where

| Copy | Where | Protects against |
|---|---|---|
| Nightly restic backup (encrypted) | `~/Library/DollarGuru/backup/restic` on the **same Mac** | Mistakes, a bad deploy, a broken database, a Docker reset |
| External drive copy (optional, below) | `/Volumes/<drive>/DollarGuru/restic` | A dead, lost or stolen Mac, if the drive lives elsewhere |
| S3 copy (optional, [backup-offsite-s3.md](backup-offsite-s3.md)) | AWS `ca-central-1` | Same, plus fire or theft at home |

**Until one of the optional copies exists, losing the Mac loses the data.** Every copy is
ciphertext: reading it needs the restic password from the recovery kit ([recovery-kit.md](recovery-kit.md)).

## Copies off the Mac: an external drive

Any drive works, in any format, because the backup is already encrypted. Give it a simple name
with no spaces in Disk Utility, for example `DGBackup`. Then:
```bash
cd ~/src/dollarguru
echo 'DG_BACKUP_DRIVE=DGBackup' >> infra/hosts/mac.local.env
make host-setup HOST=mac          # installs ca.dollarguru.backup-copy
```
Every time that drive is plugged in, the Mac mirrors the backup to `/Volumes/DGBackup/DollarGuru/restic`
and shows a notification ("Backup copied to DGBackup"). Plug it in weekly, wait for the notification,
eject it, and keep it away from the Mac. The log is `~/Library/Logs/DollarGuru/ca.dollarguru.backup-copy.log`.

## What runs by itself
| When | What | Alert |
|---|---|---|
| Every night 03:30 (run on wake if the lid was closed) | `backup.sh --if-due`: `dg-dump` in the Postgres container (as `dg_backup`, one snapshot for dump and manifest), then restic to `$DG_BACKUP_DIR/restic`, `forget` 7/8/12, `prune` on Sundays, then the S3 copy if configured | macOS notification + Healthchecks.io `/fail` |
| Before every deploy and restore | The same backup, tagged `pre-deploy` / `pre-restore` | the deploy stops if it fails |
| 1st of the month 04:30 | `drill.sh --if-due` | notification + drill check `/fail` |
| Every 5 minutes (worker) | Stack heartbeat when the database and `/readyz` are healthy | Healthchecks.io when it goes quiet |

Each run is a row in `ops_run`: `make ops-status`.

## By hand
```bash
make backup                       # now
make backup-verify                # restic check of every repo; READ_DATA=5% reads a sample of the data
make backup-copy                  # the S3 copy now
make drill [FROM=primary]         # restore drill in the isolated dollarguru-drill project
```

## Restore into prod (disaster recovery)
```bash
make restore SNAPSHOT=latest [FROM=offsite]
```
It asks you to type `restore`. Order: fetches the snapshot first (so `latest` means before this restore), backs up what is there now (`pre-restore`), replaces the database and blobs, runs the drill checks against the backup's manifest, migrates, starts. `ops_run` rows written after the snapshot are lost with the rest of the replaced data.

To restore an older snapshot, list the recent backups with their snapshot ids (needs Postgres running):
```bash
docker exec -u postgres dollarguru-prod-postgres-1 psql -d dollarguru -c \
  "SELECT started_at, status, detail->>'tag' AS tag, detail->>'snapshot' AS snapshot
     FROM ops_run WHERE kind = 'backup' ORDER BY started_at DESC LIMIT 15"
make restore SNAPSHOT=<snapshot id>
```

## Upgrading Postgres to a new major version
Postgres cannot open a data directory from an older major version, so a new major (for example 17 to 19, when a Dependabot bump of the `postgres` image merges) is a backup on the old version and a restore on the new one. `deploy.sh` and `prod.sh up` check this first and stop, changing nothing, if the prod volume's version differs from the image in `compose.prod.yaml`.
```bash
# 1. Still on the old version (before pulling the commit that bumps the image), stack up:
make backup
make drill                        # optional: the drill already restores into the NEW image once pulled
# 2. Pull the commit with the new image, then:
make restore SNAPSHOT=latest      # backs up again (pre-restore), recreates the volume on the new
                                  # major, restores, runs the drill checks, migrates, starts
make ops-status
```
`pg_dump` runs inside the old server's container and `pg_restore` inside the new one; a newer `pg_restore` reads an older dump. Keep the `pre-restore` snapshot until a nightly backup on the new version has passed a drill. From Postgres 18 the official image keeps its data in `/var/lib/postgresql/<major>/docker`, so the volume is mounted at `/var/lib/postgresql`.

The dev database (`make dev`) holds only the synthetic Rivera household: after a major bump, `docker compose -f infra/compose.yaml --profile dev down -v`, then `make dev` again.

## A failed drill
The output lists each problem as `check: message`:
- `counts` / `audit`: the restored data differs from what the manifest says was dumped. Run `make backup` then `make drill` again; if it repeats, keep the failing snapshot and investigate before it ages out.
- `chain`: an audit hash chain does not verify. Treat as possible tampering.
- `isolation` / `catalogue`: a table lacks RLS or a policy leaks. This is a code bug: fix before the next deploy.
- `schema`: the image is newer than the backup; run the drill again after the next backup.
