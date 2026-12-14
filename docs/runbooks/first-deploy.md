# Runbook · First deploy on your Mac

Your one-time steps for M0.6 (`docs/specs/M0.6.md` §9). About 45 minutes. Nothing here needs real financial data; the stack starts empty.

## 1. Accounts and apps
1. **Docker Desktop** for Apple silicon; Settings → General → "Start Docker Desktop when you sign in". Give it at least 4 GB of memory.
2. **GitHub CLI**: `brew install gh && gh auth login` (used to verify that images were built by this repo's CI).
3. **Tailscale admin console** (tailnet settings):
   - DNS: enable MagicDNS and HTTPS certificates.
   - Access controls: add `"tagOwners": {"tag:dollarguru": ["autogroup:admin"]}` and a rule that lets only your devices reach `tag:dollarguru:443`.
   - Settings → Keys: generate an auth key that is **single-use, pre-approved and tagged `tag:dollarguru`**. Keep it for step 4.
4. **Healthchecks.io** (free): create three checks.
   - `dollarguru-stack`: schedule cron `*/5 8-22 * * *`, time zone America/Toronto, grace 30 minutes (quiet overnight, when the laptop sleeps).
   - `dollarguru-backup`: cron `30 3 * * *`, grace 18 hours (a closed lid delays it until morning).
   - `dollarguru-drill`: cron `30 4 1 * *`, grace 3 days.
   - Integrations: Email (on by default) and **ntfy** (install the ntfy iPhone app and subscribe to a long random topic name) for pushes.

## 2. Registry login (once)
Create a fine-grained GitHub token with **read:packages** only, then:
```bash
docker login ghcr.io -u RdWannaBeCoder      # paste the token; Docker Desktop stores it in the Keychain
```

## 3. Host setup and vault
```bash
cd ~/Developer/dollarguru                   # your clone
cp infra/hosts/mac.env infra/hosts/mac.local.env   # then edit: keep only DG_TAILNET_DNS=<your-tailnet>.ts.net
make host-setup HOST=mac                    # checks FileVault/Docker, creates ~/Library/DollarGuru, LaunchAgents
make secrets-init                           # creates the vault; PRINTS THE RECOVERY KIT ONCE
```
Store both recovery-kit lines in your password manager now (`docs/runbooks/recovery-kit.md`).

## 4. Secrets for outside services
Each value is prompted without echo; nothing goes in shell history.
```bash
make secrets-set NAME=ts_authkey             # the auth key from 1.3
make secrets-set NAME=heartbeat_stack_url    # https://hc-ping.com/<uuid> of each check
make secrets-set NAME=heartbeat_backup_url
make secrets-set NAME=heartbeat_drill_url
```

## 5. Deploy
```bash
make prod-deploy        # pulls the main images by digest, verifies attestations, migrates, starts
make ops-status
```
On your iPhone (Tailscale app on): open `https://dollarguru.<tailnet>.ts.net/readyz` in Safari: `{"status":"ready",...}`.

## 6. Exit test (spec §8)
1. Close the lid overnight. Next morning `make ops-status` shows a `catch_up` run and the nightly backup.
2. `make drill` passes.
3. Migration rehearsal on a throwaway Ubuntu VM (UTM is fine, `infra/hosts/linux/cloud-init.yaml`): `docs/runbooks/host-migration.md`, then wipe the VM.

## Later: offsite copy
When you want protection against a lost or stolen laptop: `docs/runbooks/backup-offsite-s3.md`.
