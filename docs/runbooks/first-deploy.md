# Runbook · First deploy on your Mac

Your one-time steps for M0.6 (`docs/specs/M0.6.md` §9). About 45 minutes. Nothing here needs real financial data; the stack starts empty.

## 1. Accounts and apps
Everything runs as your everyday macOS user, which need not be an admin (as for the iOS setup,
`docs/runbooks/ios-release.md` step 4). Only the Docker Desktop install needs an admin, once.

1. **Docker Desktop** for Apple silicon. Download it to `/tmp` (the admin account cannot read your
   Downloads folder), then, as your user (`su` asks for the admin's password, `sudo` asks again):
   ```bash
   curl -fL -o /tmp/Docker.dmg https://desktop.docker.com/mac/main/arm64/Docker.dmg
   su <admin-short-name> -c "sudo hdiutil attach /tmp/Docker.dmg \
     && sudo /Volumes/Docker/Docker.app/Contents/MacOS/install --accept-license --user $USER \
     && sudo hdiutil detach /Volumes/Docker"
   ```
   `--user` does the privileged setup during install, so Docker Desktop then runs for your user
   without asking for an admin. Open it, then Settings → General → "Start Docker Desktop when you
   sign in", and Resources → at least 4 GB of memory.
2. **GitHub CLI** in `~/.local/bin` (no Homebrew), used to verify that images were built by this
   repo's CI:
   ```bash
   cd ~/.cache/dg-tools
   curl -fsSLo gh.zip https://github.com/cli/cli/releases/download/v2.107.0/gh_2.107.0_macOS_arm64.zip
   echo '91e143fc21df77ec3130b7e68711f71075dd6aae330296f25fc8819a2f574fbe  gh.zip' | shasum -a 256 -c
   unzip -oq gh.zip && cp gh_2.107.0_macOS_arm64/bin/gh ~/.local/bin/ && gh --version
   gh auth login --with-token     # paste a fine-grained token: this repo only, Attestations read
   ```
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
GitHub's container registry does not accept fine-grained tokens, so create a **classic** token
with only the **read:packages** scope (and an expiry), then:
```bash
docker login ghcr.io -u RdWannaBeCoder      # paste the token; Docker Desktop stores it in the Keychain
```

## 3. Host setup and vault
```bash
cd ~/src/dollarguru                         # your clone
cat > infra/hosts/mac.local.env <<'EOF'          # git-ignored; your values
DG_TAILNET_DNS=<your-tailnet>.ts.net
DG_APPLE_TEAM_ID=<Team ID>
DG_APPLE_BUNDLE_ID=app.dollarguru.ios
EOF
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
