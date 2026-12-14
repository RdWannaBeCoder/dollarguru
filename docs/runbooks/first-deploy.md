# Runbook · First deploy on your Mac

Your one-time steps for M0.6 (`docs/specs/M0.6.md` §9). About an hour. The stack starts empty;
nothing here needs real financial data.

Everything runs as your everyday macOS user, which need not be an admin. Only two things need the
admin's password, once each: the Docker Desktop install (step 1) and turning FileVault on if it is
off (step 6). The server runs in Docker; its Tailscale connection is a container inside the stack,
so the Mac itself does not need the Tailscale app.

What you end with: `https://dollarguru.<tailnet>.ts.net` reachable only from your tailnet devices,
a nightly encrypted backup in `~/Library/DollarGuru/backup`, and phone alerts when something stops.

## 0. Before you start
- The repo is cloned at `~/src/dollarguru` and `~/.local/bin` is on your `PATH`
  (`docs/runbooks/ios-release.md` step 4).
- A password manager is open: step 7 prints two lines you must save immediately.

## 1. Docker Desktop (admin once)
Download to `/tmp` (the admin account cannot read your Downloads folder), then install with
`--user`, which does the privileged setup now so Docker never asks you for an admin later:
```bash
curl -fL -o /tmp/Docker.dmg https://desktop.docker.com/mac/main/arm64/Docker.dmg
su <admin-short-name> -c "sudo hdiutil attach /tmp/Docker.dmg \
  && sudo /Volumes/Docker/Docker.app/Contents/MacOS/install --accept-license --user $USER \
  && sudo hdiutil detach /Volumes/Docker"
rm /tmp/Docker.dmg
```
Open Docker from Applications (skip the Docker account sign-in). In Settings:
- General: **Start Docker Desktop when you sign in** on.
- Resources → Advanced: memory **4 GB** or more. Apply & restart.

Check: `docker info --format '{{.ServerVersion}}'` prints a version.

## 2. GitHub CLI (verifies the server images were built by this repo's CI)
```bash
mkdir -p ~/.cache/dg-tools && cd ~/.cache/dg-tools
curl -fsSLo gh.zip https://github.com/cli/cli/releases/download/v2.107.0/gh_2.107.0_macOS_arm64.zip
echo '91e143fc21df77ec3130b7e68711f71075dd6aae330296f25fc8819a2f574fbe  gh.zip' | shasum -a 256 -c
unzip -oq gh.zip && cp gh_2.107.0_macOS_arm64/bin/gh ~/.local/bin/
```
Token: github.com → Settings → Developer settings → Personal access tokens → **Fine-grained** →
Generate. Repository access: *Only select repositories* → `dollarguru`. Permissions: **Attestations:
Read** (Metadata: Read is added automatically). Expiry: 1 year. Then:
```bash
gh auth login --with-token     # no prompt is shown: paste the token, press Return, then Ctrl-D
gh auth status                 # "Logged in to github.com account RdWannaBeCoder"
```

## 3. Registry login (the server images are private)
GitHub's container registry does not accept fine-grained tokens. Create a **classic** token:
Personal access tokens → **Tokens (classic)** → Generate new token (classic). Scope: only
**read:packages**. Expiry: 1 year. Then:
```bash
docker login ghcr.io -u RdWannaBeCoder     # paste the classic token at "Password:"
```
Expect `Login Succeeded`. Docker Desktop keeps it in your Keychain.

## 4. Tailscale (admin console, login.tailscale.com)
1. **DNS** page: note the **Tailnet name** (e.g. `tail1a2b3c.ts.net`). Turn on **MagicDNS** and,
   under it, **HTTPS Certificates**.
2. **Access controls** page, JSON editor. Add the tag owner at the top level of the policy:
   ```json
   "tagOwners": { "tag:dollarguru": ["autogroup:admin"] },
   ```
   The default policy lets your own devices reach everything, which is enough. To allow only
   HTTPS to the server, replace the default allow-all grant with:
   ```json
   "grants": [ { "src": ["autogroup:member"], "dst": ["tag:dollarguru"], "ip": ["tcp:443"] } ],
   ```
   Save.
3. **Settings → Keys → Generate auth key**: Reusable **off**, Ephemeral **off**, Pre-approved
   **on**, Tags **on** → `tag:dollarguru`, expiry 1 day. Copy the `tskey-auth-…` value for step 8.
4. **iPhone**: install the Tailscale app and sign in to the same tailnet.

## 5. Healthchecks.io (free account; alerts when the Mac stops checking in)
Create a project "DollarGuru", then three checks (Add Check → Cron):

| Name | Cron | Time zone | Grace |
|---|---|---|---|
| `dollarguru-stack` | `*/5 8-22 * * *` | America/Toronto | 30 minutes |
| `dollarguru-backup` | `30 3 * * *` | America/Toronto | 18 hours |
| `dollarguru-drill` | `30 4 1 * *` | America/Toronto | 3 days |

Each check's page shows a ping URL `https://hc-ping.com/<uuid>`: you paste them in step 8.
Integrations: Email is on. For phone pushes add **ntfy**: install the ntfy iPhone app, subscribe to
a long random topic (e.g. from `openssl rand -hex 16`), and enter the same topic in Healthchecks.

## 6. Host setup
FileVault must be on: `fdesetup status` should say `FileVault is On.` If not, the admin turns it
on in System Settings → Privacy & Security → FileVault (it encrypts in the background).
```bash
cd ~/src/dollarguru && git pull
printf 'DG_TAILNET_DNS=%s\nDG_APPLE_TEAM_ID=%s\nDG_APPLE_BUNDLE_ID=app.dollarguru.ios\n' \
  "<tailnet>.ts.net" "<Team ID>" > infra/hosts/mac.local.env     # git-ignored
make host-setup HOST=mac
```
`mac.local.env` holds only these three lines (it is read after `mac.env` and overrides it); do not
copy `mac.env` into it. `<Team ID>` is on developer.apple.com → Membership. `host-setup` checks FileVault and Docker,
creates `~/Library/DollarGuru` (data, backups) and installs per-user LaunchAgents (start at login,
nightly backup 03:30, monthly drill). It ends with "Mac ready for DollarGuru (mac)".

## 7. Vault and recovery kit
```bash
make secrets-init
```
It pulls the server images (and verifies their attestation, steps 2–3), creates an encryption
identity in your Keychain and an encrypted vault with generated database and backup passwords,
then prints **two lines once**: `vault identity: AGE-SECRET-KEY-1…` and `restic password: …`.
Save both now in your password manager as one note, "DollarGuru recovery kit"
(`docs/runbooks/recovery-kit.md`). Without them a backup cannot be restored on another Mac.

## 8. Secrets for outside services
Each command prompts with nothing echoed; paste and press Return.
```bash
make secrets-set NAME=ts_authkey             # tskey-auth-… from step 4.3
make secrets-set NAME=heartbeat_stack_url    # ping URL of dollarguru-stack
make secrets-set NAME=heartbeat_backup_url   # ping URL of dollarguru-backup
make secrets-set NAME=heartbeat_drill_url    # ping URL of dollarguru-drill
make secrets-list                            # names only, never values
```

## 9. Deploy
```bash
make prod-deploy
make ops-status
```
`prod-deploy` pulls the images by digest, checks their attestations, starts Postgres, runs the
migrations and reference data, starts the API, worker, dispatcher and Tailscale, and rolls back on
failure. The first run takes a few minutes. `ops-status` should list every container as healthy.

Check from the iPhone (Tailscale on): Safari → `https://dollarguru.<tailnet>.ts.net/readyz` →
`{"status":"ready",...}`. Then open DollarGuru from TestFlight and sign in with Apple.

In the Tailscale admin, Machines now shows `dollarguru` tagged `tag:dollarguru`. The auth key was
single-use; you can delete it.

## If a step fails
| Message | Fix |
|---|---|
| `cannot pull ghcr.io/...` | Step 3 (`docker login ghcr.io`), or the token lacks `read:packages`. |
| `has no valid build attestation` | Step 2: `gh auth status`; the token needs Attestations: Read on this repo. |
| `start Docker Desktop` | Open Docker and wait for "Engine running". |
| `turn FileVault on first` | Step 6. |
| `/readyz` does not load on the phone | Tailscale app on? `make prod-logs SVC=tailscale`; HTTPS Certificates on (4.1)? |
| Sign-in fails with an attestation error | `DG_APPLE_TEAM_ID` in `mac.local.env` must be the Team ID; then `make prod-deploy` again. |

## 10. Exit test (spec §8), over the next days
1. Close the lid overnight. Next morning `make ops-status` shows a `catch_up` run and the nightly backup.
2. `make drill` passes.
3. Migration rehearsal on a throwaway Ubuntu VM (UTM is fine, `infra/hosts/linux/cloud-init.yaml`):
   `docs/runbooks/host-migration.md`, then wipe the VM.

## Later: offsite copy
When you want protection against a lost or stolen laptop: `docs/runbooks/backup-offsite-s3.md`.
