# Runbook · Set up the server on a Mac (first time, new or replacement Mac)

Use this the first time you run DollarGuru on a Mac, and when you set up a new or replacement Mac.
It gets you to `https://dollarguru.<tailnet>.ts.net/readyz` answering on your iPhone. Allow about
an hour. The app side (Xcode, TestFlight) is [ios-release.md](ios-release.md).

**Replacing a Mac that has data on it?** Do §0–§6 here on the new Mac, then follow
[host-migration.md](host-migration.md) instead of §7–§9, because those steps would create a new,
empty server.

Everything runs as your everyday macOS user, which doesn't need to be an admin. The server runs in
Docker. Its Tailscale connection is a container inside the stack, so **the Mac itself does not
need the Tailscale app**. Two steps need an admin's password once each: installing Docker Desktop
(§1) and turning FileVault on if it's off (§5).

## 0. Before you start

- [ ] The admin account's short name and password (only for §1, and §5 if FileVault is off). To
      find the short name: System Settings → Users & Groups, or `dscl . -read /Groups/admin GroupMembership`.
- [ ] A Tailscale account (free Personal plan). Sign up at tailscale.com with the same login you'll use on your iPhone.
- [ ] A Healthchecks.io account (free).
- [ ] Your password manager open: §7 prints two lines **once**.
- [ ] Your Apple Developer Team ID: developer.apple.com → Account → Membership details → Team ID
      (10 characters, like `AB12CD34EF`).
- [ ] At least 20 GB free disk space (`df -h ~`).

## 1. Docker Desktop (admin once)

Download to `/tmp`, because the admin account can't read your Downloads folder. Then install with
`--user`, which does the privileged setup now so Docker never asks for an admin later. `su` asks for
the admin's password, then `sudo` asks for it again:
```bash
curl -fL -o /tmp/Docker.dmg https://desktop.docker.com/mac/main/arm64/Docker.dmg
su <admin-short-name> -c "sudo hdiutil attach /tmp/Docker.dmg \
  && sudo /Volumes/Docker/Docker.app/Contents/MacOS/install --accept-license --user $USER \
  && sudo hdiutil detach /Volumes/Docker"
rm /tmp/Docker.dmg
```
Ignore the "hdiutil is deprecated" warnings. The last line printed should be `"diskN" ejected.`

Open **Docker** from Applications and skip the Docker account sign-in. In Docker's Settings:
- **General:** turn on *Start Docker Desktop when you sign in to your computer*.
- **Resources → Advanced:** set Memory to **4 GB** or more, then *Apply & restart*.

Check:
```bash
docker info --format '{{.ServerVersion}}'     # prints Docker's version number, no error
```

## 2. The repo, in `~/src/dollarguru`

Keep the clone **outside** Documents, Desktop, Downloads and iCloud Drive. macOS blocks background
jobs (the login start and the nightly backup) from reading those folders unless they get Full
Disk Access, and `make host-setup` now warns if the repo is there.

Create a fine-grained token at github.com → Settings → Developer settings → Fine-grained tokens →
Generate new token: Repository access *Only select repositories* → `dollarguru`; Permissions →
Contents **Read and write**; an expiry date. Then:
```bash
mkdir -p ~/src && git clone https://github.com/RdWannaBeCoder/dollarguru.git ~/src/dollarguru
cd ~/src/dollarguru && git status --short     # prints nothing
```
When git asks, the username is `RdWannaBeCoder` and the password is the token. git keeps it in
your Keychain. When the token expires, git asks again: make a new one the same way.

**Already have a clone somewhere else** (for example `~/Documents/Projects/DollarGuru/dollarguru`)
and the server is running from it? Move it, then re-run `host-setup` so the background jobs point
at the new place. Your data is in `~/Library/DollarGuru` and Docker volumes, so it doesn't move:
```bash
cd ~/Documents/Projects/DollarGuru/dollarguru && make prod-stop
mkdir -p ~/src && mv ~/Documents/Projects/DollarGuru/dollarguru ~/src/dollarguru
cd ~/src/dollarguru && make host-setup HOST=mac      # rewrites the LaunchAgents and starts the stack
make ops-status
```
Quit Xcode first if it has the project open, then reopen it from the new place
(`cd ~/src/dollarguru/ios && xcodegen generate && open DollarGuru.xcodeproj`).

## 3. Tailscale (admin console, login.tailscale.com)

1. **DNS** page: note the **Tailnet name**, like `tail1a2b3c.ts.net`. You need it in §5 and for
   the app. Turn on **MagicDNS** and, below it, **HTTPS Certificates**.
2. **Access controls** page → JSON editor. Add this line at the top level of the policy, then Save:
   ```json
   "tagOwners": { "tag:dollarguru": ["autogroup:admin"] },
   ```
   The default policy lets every device in your tailnet reach every other one. To let people
   reach only the DollarGuru server over HTTPS (recommended before you invite anyone else, see
   [iphone-setup.md](iphone-setup.md)), replace the default `grants` (or `acls`) block with:
   ```json
   "grants": [ { "src": ["autogroup:member"], "dst": ["tag:dollarguru"], "ip": ["tcp:443"] } ],
   ```
   This also stops your own devices reaching each other over Tailscale. The Mac isn't on the
   tailnet itself, so DollarGuru doesn't need that.
3. **Settings → Keys → Generate auth key**: Reusable **off**, Ephemeral **off**, Pre-approved
   **on**, Tags **on** → `tag:dollarguru`, Expiration 1 day. Copy the `tskey-auth-…` value now (it's
   shown only once) and keep it for §8. If more than a day passes before §8, make a new one.
4. On your iPhone: install the Tailscale app and sign in with the same login ([iphone-setup.md](iphone-setup.md) §1).

## 4. Healthchecks.io (alerts when the Mac stops checking in)

Create a project "DollarGuru", then three checks (Add Check → Cron):

| Name | Cron expression | Time zone | Grace time |
|---|---|---|---|
| `dollarguru-stack` | `*/5 8-22 * * *` | America/Toronto | 30 minutes |
| `dollarguru-backup` | `30 3 * * *` | America/Toronto | 18 hours |
| `dollarguru-drill` | `30 4 1 * *` | America/Toronto | 3 days |

Each check's page shows a ping URL `https://hc-ping.com/<uuid>`. Keep the three for §8.
Email alerts are on by default. For phone pushes, install the **ntfy** iPhone app, subscribe to a
long random topic (make one with `openssl rand -hex 16`), and add an ntfy integration with the
same topic in Healthchecks.

## 5. FileVault, machine settings, host setup

FileVault must be on:
```bash
fdesetup status        # must print: FileVault is On.
```
If it's off, the admin turns it on in System Settings → Privacy & Security → FileVault. It
encrypts in the background, and you can carry on.

Write the machine-only settings. Put your tailnet name and Team ID in the first two lines, then
paste all of it. It **replaces** the file with exactly three lines:
```bash
TAILNET=tail1a2b3c.ts.net
TEAM_ID=AB12CD34EF
cd ~/src/dollarguru
printf 'DG_TAILNET_DNS=%s\nDG_APPLE_TEAM_ID=%s\nDG_APPLE_BUNDLE_ID=app.dollarguru.ios\n' \
  "$TAILNET" "$TEAM_ID" > infra/hosts/mac.local.env
cat infra/hosts/mac.local.env
```
Don't copy `mac.env` into `mac.local.env`. `mac.local.env` is read after `mac.env` and overrides it,
so a copy brings back placeholders such as `example.ts.net`. Later you may append optional lines
(a backup drive, the S3 copy), each documented where it's used.

Then:
```bash
make host-setup HOST=mac
```
It checks FileVault and Docker, creates `~/Library/DollarGuru` (data and backups) and
`~/Library/Logs/DollarGuru`, remembers `mac` in `.dg-host` (so later commands don't need `HOST=`)
and installs the LaunchAgents: start the stack at login, back up nightly at 03:30, run the drill
monthly. It ends with `Mac ready for DollarGuru (mac)`. The power-settings list it prints is for
information only.

## 6. Replacing a Mac that has data? Stop here.

Go to [host-migration.md](host-migration.md) §2. It restores the vault, database and settings from
your backup, so you skip §7–§9. Then come back for §10 and §11.

## 7. Vault and recovery kit

```bash
make secrets-init
```
It builds the two server images from your checkout (5–10 minutes the first time; it refuses if
`git status --short` shows anything). Then it creates an encryption identity in your Keychain and
an encrypted vault with generated database and backup passwords. Finally it prints **two lines,
once**:
```
vault identity: AGE-SECRET-KEY-1…
restic password: …
```
Save both now in your password manager as one secure note, "DollarGuru recovery kit"
([recovery-kit.md](recovery-kit.md)). Without them, no other Mac can read your backups.

## 8. Secrets for outside services

Each command shows a prompt that hides what you paste. Paste the value and press Return:
```bash
make secrets-set NAME=ts_authkey             # tskey-auth-… from §3.3
make secrets-set NAME=heartbeat_stack_url    # ping URL of dollarguru-stack
make secrets-set NAME=heartbeat_backup_url   # ping URL of dollarguru-backup
make secrets-set NAME=heartbeat_drill_url    # ping URL of dollarguru-drill
make secrets-list                            # names only, never values
```
`secrets-list` must show `ts_authkey` and the three `heartbeat_*` names. `make prod-deploy` refuses
to start without `ts_authkey`, because without it the server can't join your tailnet.

## 9. Deploy

```bash
make prod-deploy
make ops-status
```
`prod-deploy` builds the images (cached, so quick after §7), starts Postgres, runs the migrations
and reference data, then starts the API, worker, dispatcher and Tailscale. If anything fails to
come up healthy, it rolls back. It ends with `==> deployed dollarguru-app:local-… (schema …)`.

`ops-status` should show every container `Up`, with `(healthy)` on api, postgres, vault and worker,
and **`tailscale` as `Up`, not `Restarting`**. Below that it lists the latest `deploy` and `catch_up`
runs as `ok`.

## 10. Check from the iPhone

1. Tailscale app on the iPhone: connected (toggle on).
2. Safari → `https://dollarguru.<tailnet>.ts.net/readyz` → `{"status":"ready",...}`. The very first
   HTTPS certificate can take a minute. If Safari says "server not found", see
   [troubleshooting.md](troubleshooting.md) §Server.
3. Open DollarGuru (from TestFlight, [iphone-setup.md](iphone-setup.md)) → Sign in with Apple → a new
   user sees **Set up your household** → Create → Home shows the household and today's USD/CAD rate.

In the Tailscale admin, Machines now lists `dollarguru` with the tag `tag:dollarguru`. The auth key
was single-use, so you can delete it under Settings → Keys.

## 11. After the first deploy

- **Get a backup copy off the Mac.** Backups are on the same disk as the database until you add a
  drive or S3: [backup-and-restore.md](backup-and-restore.md) §"Copies off the Mac".
- **Keep the Mac awake and plugged in.** The server is unreachable while the Mac sleeps. See
  [restart-and-recovery.md](restart-and-recovery.md).
- **Phase 0 exit test, over the next days:**
  1. After a night with the lid closed, `make ops-status` shows a `catch_up` run and the nightly `backup` as `ok`.
  2. `make drill` passes.
  3. Rehearse a move on a throwaway Ubuntu VM (UTM is fine, `infra/hosts/linux/cloud-init.yaml`)
     with [host-migration.md](host-migration.md), then wipe the VM.

Errors at any step: [troubleshooting.md](troubleshooting.md).
