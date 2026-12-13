# Runbook · Move DollarGuru to another host (lift and shift)

Applies to: Mac → Mac, Mac → Mac mini, Mac → Linux cloud VM, and back. Design: ADR-021. Moving to or from **AWS mode** adds RDS/S3 restore targets and a key re-wrap: see `10-deployment-modes.md` §4 (ADR-023).
Expected downtime: about 15–30 minutes. Data loss: none (the final backup is taken after the stack stops).

## 0. Before you start
- New host has: Tailscale installed and logged into your tailnet; a Docker runtime (macOS: OrbStack, Docker Desktop or Colima; Linux: Docker Engine); git; `make`; restic.
- You have the restic repository password and the vault master key (Keychain export or your printed recovery copy).
- Pick the host profile: `infra/hosts/mac.env`, `infra/hosts/macmini.env` or `infra/hosts/vm.env` (copy one and adjust `DG_DATA_DIR`, memory limits).

## 1. Prepare the new host
```bash
git clone https://github.com/RdWannaBeCoder/dollarguru && cd dollarguru
make host-setup HOST=<profile>        # installs launchd plists (macOS) or systemd units (Linux), creates DG_DATA_DIR
make prod-build HOST=<profile>        # builds multi-arch images locally (or pulls from GHCR if enabled)
```

## 2. Freeze and back up the old host
```bash
make prod-stop                        # stops scheduler + worker first, then api/agent/mcp; postgres last
make backup TAG=migration             # pg_dump + blobs → restic (external drive)
make backup-verify TAG=migration      # restic check + snapshot listing
```

## 3. Move the backup
- External drive: unplug it from the old host and plug it into the new one, **or**
- Copy over Tailscale: `restic copy` / `rsync` of the restic repository to the new host (it is encrypted at rest; transport is the tailnet).

## 4. Restore on the new host
```bash
make secrets-import HOST=<profile>    # puts the vault master key into Keychain / tmpfs / KMS as appropriate
make restore TAG=migration HOST=<profile>
make migrate                          # alembic upgrade head (no-op if already current)
make prod-up HOST=<profile>
make drill-checks                     # row counts, invariant tests, sample queries, sync dry-run
```

## 5. Move the name
- In the Tailscale admin console: rename the old node (e.g. `dollarguru-old`), then name the new node `dollarguru` (MagicDNS). Re-run `make tailscale-serve` on the new host.
- The iPhone app keeps using `dollarguru.<tailnet>.ts.net`; reopen it and pull to refresh.

## 6. Verify, then retire the old host
- Console health page: all connections healthy, scheduler caught up, the next backup is scheduled.
- Trigger one manual sync per institution; confirm new transactions arrive.
- Keep the old host's data for 14 days (stack disabled: `make host-disable`), then wipe it: `make host-wipe` (destroys volumes and Keychain items).

## Rollback
If any check in step 4–6 fails: stop the new host (`make prod-stop`), give the `dollarguru` name back to the old node, then `make prod-up` on the old host. Nothing on the old host was changed except stopping it.
