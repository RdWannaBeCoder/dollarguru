# Runbook · Move DollarGuru to another host (lift and shift)

Applies to: Mac → Mac, Mac → Mac mini, Mac → Linux VM, and back. Design: ADR-021, `docs/specs/M0.6.md` §4.8–4.10. Moving to or from **AWS mode** adds RDS/S3 restore targets and a key re-wrap: see `10-deployment-modes.md` §4 (ADR-023).
Expected downtime: about 15–30 minutes. Data loss: none (the final backup is taken by `migrate-host-export`, which then stops the stack).

## 0. Before you start
- New host has: Docker Desktop (macOS) or Docker Engine (Linux, `infra/hosts/linux/cloud-init.yaml` for a VM), git, `make`, the GitHub CLI (`gh`, to verify image attestations) and `docker login ghcr.io` done (`docs/runbooks/first-deploy.md` §2). **Tailscale is not needed on the host**: the stack runs its own Tailscale node.
- You have the **recovery kit** from your password manager: the vault identity (`AGE-SECRET-KEY-1…`) and the restic password (`docs/runbooks/recovery-kit.md`).
- Pick the host profile: `infra/hosts/mac.env`, `macmini.env` or `vm.env`. Machine-specific values (tailnet DNS name, offsite repo) go in the git-ignored `infra/hosts/<profile>.local.env`.

## 1. Prepare the new host
```bash
git clone https://github.com/RdWannaBeCoder/dollarguru && cd dollarguru
make host-setup HOST=<profile>        # checks, data folder, LaunchAgents (macOS) or systemd units (Linux)
```

## 2. Freeze the old host
```bash
make migrate-host-export              # final backup (+ offsite copy if configured), then prod-stop
```

## 3. Get the backup to the new host
- **Offsite S3 copy on:** nothing to move; use `FROM=offsite` below.
- **Otherwise:** copy the old host's `DG_BACKUP_DIR` (a restic repository, already encrypted) to the new host's `DG_BACKUP_DIR`, by external drive or `rsync` over the tailnet. On Linux, keep it owned by uid 10001 (`sudo chown -R 10001:10001 <dir>`).

## 4. Restore on the new host
```bash
make migrate-host-import SOURCE_HOST=<old DG_HOST_NAME> [FROM=offsite]
```
It asks for the vault identity and the restic password (and S3 keys for `FROM=offsite`), never echoing them; recovers the vault file from the backup; checks the identity opens it; then runs `make restore`: Postgres is created fresh with the roles and passwords from that vault, `pg_restore` runs in one transaction, blobs are copied, the drill checks compare the result with the backup's manifest, migrations run, and the stack starts. Then run `make drill` once.

## 5. Move the name
- Tailscale admin console: **remove** the old `dollarguru` node (or rename it `dollarguru-old`). Create a new single-use, pre-approved auth key tagged `tag:dollarguru`, then `make secrets-set NAME=ts_authkey` and `make prod-up`. The sidecar logs in as `dollarguru`.
- The iPhone app keeps using `dollarguru.<tailnet>.ts.net`; reopen it and pull to refresh.

## 6. Verify, then retire the old host
- `make ops-status`: deploy, backup and catch-up runs recorded; `https://dollarguru.<tailnet>.ts.net/readyz` answers from the phone.
- Update the Healthchecks.io stack check if the old host was paused rather than stopped (it should go quiet).
- Keep the old host stopped for 14 days (`make host-disable` there), then `make host-wipe CONFIRM=wipe` (removes the stack, its volumes, the vault file and deploy state; backups are kept), and delete the Keychain item `ca.dollarguru.vault`.

## Rollback
If any check in steps 4–6 fails: `make prod-stop` on the new host, remove its Tailscale node, then `make host-setup` and `make prod-up` on the old host. Nothing on the old host changed except stopping it.
