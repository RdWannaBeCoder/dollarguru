# Runbook · Move DollarGuru to a new or replacement Mac (or another host)

Applies to Mac → Mac, Mac → Mac mini, Mac → Linux VM, and back. Design: ADR-021,
`docs/specs/M0.6.md` §4.8–4.10. Moving to or from **AWS mode** adds RDS/S3 restore targets and a key
re-wrap: see `10-deployment-modes.md` §4 (ADR-023).

The server keeps the same address (`dollarguru.<tailnet>.ts.net`), so **phones need no new app
build** and nobody signs in again. Expected downtime: 30–60 minutes, most of it the first image
build. Data loss: none when the old Mac still works (its final backup is taken at the freeze).

## 0. Before you start

- [ ] **The recovery kit** from your password manager: `vault identity: AGE-SECRET-KEY-1…` and the
      restic password ([recovery-kit.md](recovery-kit.md)). Without both, the backup can't be read.
- [ ] **The new Mac is prepared**: [mac-server-setup.md](mac-server-setup.md) §0–§5 (Docker Desktop,
      repo at `~/src/dollarguru`, `mac.local.env`, `make host-setup HOST=mac`). **Don't** run
      `make secrets-init` there: it would create a new, empty vault.
- [ ] A way to carry the backup: an external drive (any format; the backup is already encrypted),
      or the offsite S3 copy if you turned it on ([backup-offsite-s3.md](backup-offsite-s3.md)).
- [ ] Your last TestFlight build number (App Store Connect → DollarGuru → TestFlight), for the new
      Mac's `Local.xcconfig`.

Use the same host profile (`mac`) on the new Mac unless it's a Mac mini (`macmini`) or a Linux VM
(`vm`). `SOURCE_HOST` below is the **old** Mac's profile name (`DG_HOST_NAME`), which is `mac`.

## 1. Old Mac: freeze and copy the backup

Skip to §1b if the old Mac is gone.
```bash
cd ~/src/dollarguru            # or wherever the old clone is
make migrate-host-export       # final backup (+ S3 copy if configured), then stops the stack
```
It prints the next steps and ends with the stack stopped. Then plug in the drive (named, say,
`DGBackup`) and copy the backup:
```bash
mkdir -p /Volumes/DGBackup/DollarGuru
rsync -a ~/Library/DollarGuru/backup/restic/ /Volumes/DGBackup/DollarGuru/restic/
```
With the S3 copy on, you can skip the drive and use `FROM=offsite` in §3.

### 1b. The old Mac is gone (dead, lost, wiped)

You need a copy of the backup that wasn't on that Mac:
- **External drive copy** (`DG_BACKUP_DRIVE`, [backup-and-restore.md](backup-and-restore.md)): it's at
  `/Volumes/<drive>/DollarGuru/restic`. Use it in §3.
- **S3 copy**: on the new Mac, add `DG_BACKUP_OFFSITE_REPO=s3:s3.ca-central-1.amazonaws.com/<bucket>/restic`
  to `infra/hosts/mac.local.env` and use `FROM=offsite` in §3. Have the S3 access key ready.
- **Neither:** the data can't be recovered (the backups were on the lost disk). Set the new Mac up
  from scratch with [mac-server-setup.md](mac-server-setup.md) §7–§10, and create the household again.

Changes made since the last nightly backup are lost in this case.

## 2. Tailscale: free the name, make a key

In the Tailscale admin:
1. **Machines** → the old `dollarguru` node → **…** → **Remove**. The new Mac's node can then take
   the name `dollarguru`, and the phones keep working without changes.
2. **Settings → Keys → Generate auth key**: Reusable off, Ephemeral off, Pre-approved on, Tags
   `tag:dollarguru`, expiry 1 day. Copy the `tskey-auth-…` for §4.

## 3. New Mac: restore

Copy the backup into place (skip with `FROM=offsite`):
```bash
mkdir -p ~/Library/DollarGuru/backup
rsync -a /Volumes/DGBackup/DollarGuru/restic/ ~/Library/DollarGuru/backup/restic/
```
Then:
```bash
cd ~/src/dollarguru && git switch main && git pull && git status --short    # prints nothing
make migrate-host-import SOURCE_HOST=mac            # add FROM=offsite to read from S3
```
It asks for the **vault identity**, then the **restic password** (and the S3 keys with
`FROM=offsite`), without showing them. Then it builds the images (5–10 minutes), recovers the vault
from the backup, checks the identity opens it, and restores: a fresh Postgres with the roles and
passwords from that vault, the data, the blobs, the drill checks against the backup's manifest, the
migrations, then the stack.

The restored vault still holds the old Mac's auth key, which was already used. So the last step
usually ends with `data restored, but the stack did not come up`, or the `tailscale` container keeps
restarting. That's expected, and §4 fixes it.

## 4. New Mac: log the server in to the tailnet

```bash
make secrets-set NAME=ts_authkey       # the key from §2
make prod-up
make ops-status                        # all Up, tailscale Up (not Restarting)
make drill                             # must end with "drill passed"
```
Tailscale admin → Machines shows `dollarguru` with `tag:dollarguru`. If it's `dollarguru-1`, the old
node wasn't removed: remove it and rename the new one to `dollarguru`.

## 5. Verify from a phone

1. iPhone (Tailscale on) → Safari → `https://dollarguru.<tailnet>.ts.net/readyz` → `"status":"ready"`.
2. Open DollarGuru and pull to refresh. Your household and data are there. The app may resync from
   scratch, which is expected after a restore.
3. Over the next day, Healthchecks.io shows the stack check pinging again. Its URLs came across in
   the vault.

## 6. New Mac: iOS builds

Do [ios-release.md](ios-release.md) §1 on the new Mac. In §1.5 set `BUILD` to one more than the last
build in App Store Connect, because the old `Local.xcconfig` didn't move. Xcode creates a new signing
certificate the first time; revoke the old Mac's on developer.apple.com → Certificates if it's gone.

## 7. Retire the old Mac (if you still have it)

Keep it stopped for 14 days in case you need to go back, then:
```bash
cd ~/src/dollarguru
make host-disable                      # removes the LaunchAgents
make host-wipe CONFIRM=wipe            # stack, volumes, vault and deploy state; backups are kept
security delete-generic-password -s ca.dollarguru.vault -a dollarguru    # the vault key
rm -rf ~/Library/DollarGuru/backup     # the old backups, once the new Mac has passed a drill
```
Then erase the Mac before it leaves your hands.

## Going back (rollback)

If anything in §3–§5 fails and the old Mac still works: on the new Mac `make prod-stop`, remove
its node in Tailscale admin, then on the old Mac `make host-setup HOST=mac` and `make prod-up`.
Nothing on the old Mac changed except that it was stopped. If its node was removed in §2, it
needs a new auth key too (`make secrets-set NAME=ts_authkey`, then `make prod-up`).

## Started `make secrets-init` on the new Mac by mistake?

`migrate-host-import` refuses when a vault exists. If that vault is new and empty:
```bash
rm -rf ~/Library/DollarGuru/vault
security delete-generic-password -s ca.dollarguru.vault -a dollarguru
```
Then run §3 again.

## Linux VM (the Phase 0 rehearsal)

The same steps work on an Ubuntu VM made from `infra/hosts/linux/cloud-init.yaml`, with
`make host-setup HOST=vm`. For a rehearsal, keep the Mac serving: run `make backup` on the Mac
instead of `make migrate-host-export`, which would stop it. Copy the backup with `rsync` over the network into the VM's
`DG_BACKUP_DIR`, then make it owned by the ops container's user:
`sudo chown -R 10001:10001 <DG_BACKUP_DIR>`. Use a different `DG_TS_HOSTNAME` in `vm.local.env`
(for example `dollarguru-rehearsal`) and skip §2.1, so the rehearsal doesn't take over the real
server's name. Wipe the VM afterwards.
