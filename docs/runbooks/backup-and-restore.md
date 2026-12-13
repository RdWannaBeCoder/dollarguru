# Runbook · Backups, restores and the drill

Design: `docs/specs/M0.6.md` §4.7–4.8.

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
Order: fetches the snapshot first (so `latest` means before this restore), backs up what is there now (`pre-restore`), replaces the database and blobs, runs the drill checks against the backup's manifest, migrates, starts. `ops_run` rows written after the snapshot are lost with the rest of the replaced data. Snapshot ids are in each backup run's `detail.snapshot` (`make ops-status` shows the runs).

## A failed drill
The output lists each problem as `check: message`:
- `counts` / `audit`: the restored data differs from what the manifest says was dumped. Run `make backup` then `make drill` again; if it repeats, keep the failing snapshot and investigate before it ages out.
- `chain`: an audit hash chain does not verify. Treat as possible tampering.
- `isolation` / `catalogue`: a table lacks RLS or a policy leaks. This is a code bug: fix before the next deploy.
- `schema`: the image is newer than the backup; run the drill again after the next backup.
