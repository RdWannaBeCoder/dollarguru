# Runbook · Restarts, power cuts, sleep and "Offline"

The server runs only while the Mac is **on, awake and logged in to your user**. This runbook covers
getting it back after a restart, a power cut, sleep or a Docker problem.

## What happens by itself after you log in

1. **Docker Desktop** starts (its *Start when you sign in* setting, from mac-server-setup.md §1).
2. The LaunchAgent `ca.dollarguru.stack` waits up to 10 minutes for Docker, then runs
   `prod.sh up`. That unlocks the vault from your Keychain into memory and starts every container,
   including Tailscale.
3. A **backup missed** while the Mac was off or asleep runs as soon as it wakes. The worker records a
   `catch_up` run for missed scheduled work.

Nothing starts before you log in. FileVault turns off automatic login, and the vault key is in your
login Keychain, which opens only when you log in. That's on purpose: a stolen Mac doesn't start
serving your data.

## After a power cut, a crash or a restart (including macOS updates)

1. At the startup screen, log in as **your user**. Your user must be able to unlock the disk at
   startup. If only the admin appears there, the admin adds you in System Settings → Privacy &
   Security → FileVault.
2. Wait 2–5 minutes (Docker starts, then the stack).
3. Check:
   ```bash
   cd ~/src/dollarguru && make ops-status
   ```
   Every container should be `Up` and `tailscale` not `Restarting`.
4. If the containers aren't listed or are stopped, start them yourself:
   ```bash
   make prod-up
   ```
   It ends with `==> stack up (dollarguru-app:local-…)`.
5. Still not starting? Read what the login job printed:
   ```bash
   tail -50 ~/Library/Logs/DollarGuru/ca.dollarguru.stack.log
   ```
   - `Operation not permitted`: the repo is in Documents, Desktop, Downloads or iCloud. Move it:
     [mac-server-setup.md](mac-server-setup.md) §2.
   - `Docker Desktop did not start within 10 minutes`: open Docker, wait for *Engine running*, `make prod-up`.
   - Anything else: [troubleshooting.md](troubleshooting.md).

`sudo fdesetup authrestart` (mentioned by `host-setup`) only skips the disk-unlock screen. You still
have to log in before the stack starts, so on this Mac it saves nothing. Just restart normally.

## Sleep and the lid

While the Mac sleeps, phones can't reach the server. The app opens with **"Offline. Showing what
was saved on this iPhone"** and catches up when the server is back. Missed backups and scheduled work
run on wake.

To keep it serving:
- Keep it plugged in and the lid open. Closing the lid sleeps a MacBook unless an external display,
  keyboard and power are connected.
- System Settings → Battery → Options → **Prevent automatic sleeping on power adapter when the
  display is off** (may ask for the admin's password).
- Without an admin: run `caffeinate -s` in a Terminal window and leave it open. It stops system sleep
  while on power until you press Ctrl-C.

The Healthchecks.io stack check expects a ping every 5 minutes from 08:00 to 22:00 (Toronto time)
and alerts after 30 quiet minutes. It doesn't alert at night.

## The app says "Offline"

Work down the list. Each step takes seconds:
1. iPhone: Tailscale app connected (toggle on)?
2. iPhone Safari: `https://dollarguru.<tailnet>.ts.net/readyz` shows `"status":"ready"`?
   - "Server not found" or it times out: the Mac is asleep or off, or the `tailscale` container is down.
   - `{"detail":"database unavailable"}` or `"schema not at head"`: the API is up but Postgres is
     down or a deploy didn't finish. `make ops-status`, then `make prod-deploy` again if needed.
3. Mac: `make ops-status`. Then `make prod-up` if anything is stopped.
4. Still offline with `/readyz` ready: check the app's sync on the server:
   ```bash
   make prod-logs SVC=api 2>&1 | grep "/v1/sync" | tail -3
   ```
   `409` means this Apple ID has no household yet: update the app (0.1.0 build 2 or later shows
   *Set up your household*). `401` means sign in again.

## Stopping and starting on purpose

```bash
make prod-stop        # scheduler side first, Postgres last; secrets leave memory
make prod-up          # unlock and start again
```
Use `prod-stop` before moving the repo, before a long trip with the Mac off, or before letting an
admin do maintenance. The login job starts the stack again at your next login.

## Docker Desktop was reset ("Clean up data", "Reset to factory defaults", reinstall)

That deletes Docker's volumes, which hold the **database**. Your vault, settings and backups are in
`~/Library/DollarGuru` and survive. Restore straight away, before a nightly backup runs on an empty
database:
```bash
cd ~/src/dollarguru && make ops-status      # note the time of the last "backup ok" run
make prod-deploy                            # rebuilds the images, starts an empty database
make restore SNAPSHOT=latest                # type "restore" when asked; latest = the last real backup
make ops-status
```
Do it before 03:30. If a nightly backup already ran on the empty database, `latest` is that empty
backup: don't restore it. The snapshot you need is the one before it, and the listing in
backup-and-restore.md needs a running database, so get help picking the snapshot id. The Tailscale node also lost its state: if
`tailscale` keeps restarting, make a new auth key (mac-server-setup.md §3.3), then
`make secrets-set NAME=ts_authkey` and `make prod-up`.
