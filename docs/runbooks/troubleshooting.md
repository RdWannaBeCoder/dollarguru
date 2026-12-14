# Runbook · Troubleshooting

Find the message or symptom you see, and run the fix. Every row is a failure that has actually
happened or that a script reports. Commands run from `~/src/dollarguru`. Useful first looks:
```bash
make ops-status                         # containers and the last runs
make prod-logs SVC=<api|worker|tailscale|postgres|vault|dispatcher> 2>&1 | tail -40
tail -50 ~/Library/Logs/DollarGuru/ca.dollarguru.stack.log     # also .backup.log, .drill.log
```

## Mac setup

| You see | Why | Fix |
|---|---|---|
| `xcode-select: error: tool 'xcodebuild' requires Xcode, but active developer directory '/Library/Developer/CommandLineTools' is a command line tools instance` | The Mac points at the Command Line Tools, not Xcode | Run the admin command in [ios-release.md](ios-release.md) §1.1. It starts with `xcode-select -s`. |
| `hdiutil: attach failed - No such file or directory` (Docker install) | The admin account can't read your Downloads, or the file is named `Docker (1).dmg` | Download to `/tmp` as in [mac-server-setup.md](mac-server-setup.md) §1. |
| `hdiutil: WARNING: 'hdiutil attach ...' is deprecated` | Just a warning | Ignore it. `"diskN" ejected.` at the end means success. |
| `turn FileVault on first` | `host-setup` requires FileVault | Admin: System Settings → Privacy & Security → FileVault → Turn On. Then re-run. |
| `start Docker Desktop (and set it to start at login)` | Docker isn't running | Open Docker, wait for *Engine running*, re-run. |
| `WARNING: the repo is in a privacy-protected folder` | The clone is in Documents, Desktop, Downloads or iCloud | Move it: [mac-server-setup.md](mac-server-setup.md) §2. |
| `set HOST=<profile>` | No `.dg-host` yet (new clone) | `make host-setup HOST=mac` once. |
| `xcodegen: command not found` / `uv: command not found` | `~/.local/bin` isn't on `PATH` in this window | `export PATH="$HOME/.local/bin:$PATH"`, or open a new Terminal window (`~/.zprofile` sets it). |

## Server deploy and secrets

| You see | Why | Fix |
|---|---|---|
| `make secrets-init` → `make: *** [secrets-init] Error 1` with nothing else | Bug in old checkouts (fixed in PR 23) | `git switch main && git pull`, then again. |
| `has no valid build attestation from RdWannaBeCoder/dollarguru; refusing to deploy it` | Old checkout, or `DG_IMAGE_SOURCE=registry` set. Attestations don't work for personal private repos. | `git pull` (the Mac builds its own images now). Remove any `DG_IMAGE_SOURCE` line from `infra/hosts/mac.local.env`. |
| `uncommitted changes in … (git status)` | `prod-deploy` / `secrets-init` only build a committed tree | [routine-update.md](routine-update.md) §3, "Uncommitted changes". |
| `the tailnet node has never logged in and the vault has no ts_authkey` | §8 of the setup was skipped | New auth key ([mac-server-setup.md](mac-server-setup.md) §3.3), `make secrets-set NAME=ts_authkey`, then the same command again. |
| `a vault already exists; use set, rekey or import` | `secrets-init` was already done on this Mac | Nothing to do. To change one value: `make secrets-set NAME=…`. |
| `an identity is already stored on this host` | The Keychain has a vault key but there's no vault file | Restoring? Use [host-migration.md](host-migration.md). Starting over on purpose? Keychain Access → delete `ca.dollarguru.vault` first. |
| `no vault (make secrets-init first)` | Deploy before §7 | [mac-server-setup.md](mac-server-setup.md) §7. |
| `nothing deployed yet (make prod-deploy)` | `prod-up` before the first deploy | `make prod-deploy`. |
| `less than 2 GB free on …` | Disk almost full | Free space. Docker Desktop → Troubleshoot / `docker image prune` removes old images (never volumes). |
| A `docker build` step fails with a kill or out-of-memory message | Docker Desktop has too little memory | Docker → Settings → Resources: 4 GB or more, Apply & restart, then again. |
| `the prod database is Postgres X but compose.prod.yaml now runs Postgres Y` | A PR bumped the Postgres major version | [backup-and-restore.md](backup-and-restore.md) "Upgrading Postgres". Nothing was changed. |
| `Deploy FAILED; rolling back` … `rolled back to … (healthy)` | The new version didn't come up | Server is on the old version and fine. `make prod-logs SVC=api` (or worker) for the error, fix through a PR. |
| `first deploy failed; see make prod-logs` | First deploy had nothing to roll back to | `make prod-logs SVC=api 2>&1 \| tail -60`, fix, `make prod-deploy`. |
| `this machine runs the real DollarGuru stack … the stack test would delete it` | `make stack-test` on the server Mac | Correct refusal. Use `make check` here instead ([routine-update.md](routine-update.md) §1). |
| `make check`: integration tests can't find Docker | Docker Desktop's socket isn't at the default path for a non-admin install | `export DOCKER_HOST=unix://$HOME/.docker/run/docker.sock`, then `make check` again. |

## Server can't be reached (phone)

| You see | Why | Fix |
|---|---|---|
| Safari on the iPhone: "server not found" for `…ts.net/readyz` | iPhone Tailscale off, Mac asleep or off, or the `tailscale` container is down | Tailscale on? Mac awake? `make ops-status`: `tailscale` must be `Up`. |
| `ops-status`: `tailscale-1 … Restarting (1)` | It can't log in to the tailnet | `make prod-logs SVC=tailscale 2>&1 \| tail -40` and read the next rows. |
| Tailscale log: `open /run/secrets/ts_authkey: no such file or directory` | No auth key in the vault | New key (mac-server-setup.md §3.3) → `make secrets-set NAME=ts_authkey` → `make prod-up`. |
| Tailscale log: `invalid key`, `key expired` or `has already been used` | Keys are single-use and last 1 day; or the node's state was lost (new Mac, Docker reset) | Same fix: a new key, `secrets-set`, `prod-up`. |
| Tailscale log mentions `tag:dollarguru` / `tags … not permitted` | `tagOwners` is missing from the policy | Add it (mac-server-setup.md §3.2), then a new key, `secrets-set`, `prod-up`. |
| The server shows up as `dollarguru-1` in Tailscale Machines | An old `dollarguru` node still exists (old Mac) | Admin → Machines → remove the old node, rename the new one to `dollarguru`. |
| `/readyz` loads but shows a certificate error, or doesn't load for the first minute | The first HTTPS certificate is being issued, or HTTPS Certificates is off | Wait a minute. Check DNS page → HTTPS Certificates on. |
| `/readyz` → `database unavailable` or `schema not at head` | Postgres down, or a deploy didn't finish | `make ops-status`; `make prod-up`; or `make prod-deploy`. |

## The app on the iPhone

| You see | Why | Fix |
|---|---|---|
| After Sign in with Apple: a blank screen with the DollarGuru logo and a lock | Privacy-cover bug in 0.1.0 (1) | Update to build 2 or later. Meanwhile swipe up to the Home Screen and reopen the app. |
| "Offline. Showing what was saved on this iPhone" | Can't reach the server, or no household yet | [restart-and-recovery.md](restart-and-recovery.md) "The app says Offline". `make prod-logs SVC=api 2>&1 \| grep /v1/sync \| tail -3`: `409` = no household (update the app; it shows *Set up your household*). |
| Sign-in fails with an attestation error | `DG_APPLE_TEAM_ID` / `DG_APPLE_BUNDLE_ID` on the server don't match the build, or a Debug build talks to the production server | Fix `infra/hosts/mac.local.env` (mac-server-setup.md §5), then `make prod-up`. Install from TestFlight, not from Xcode. |
| "Face ID changed" and back at Sign in with Apple | A face was enrolled or removed | Expected: sign in again. |
| The app asks to sync from scratch | The server was restored from a backup | Expected. |
| TestFlight still shows the old build | Apple is still processing it (5–30 min) | Wait for the email, then pull to refresh in TestFlight. Check App Store Connect → TestFlight for *Missing Compliance* (answer it). |
| DollarGuru isn't in the TestFlight app | That Apple ID isn't an internal tester | [iphone-setup.md](iphone-setup.md) §5.2. |

## Xcode and the iOS build

| You see | Why | Fix |
|---|---|---|
| Signing: "Communication with Apple failed… no devices" / no profile | The team has no registered iPhone | [ios-release.md](ios-release.md) §1.4. |
| Xcode says Developer Mode is off | Needed to run from Xcode | iPhone: Settings → Privacy & Security → Developer Mode on, restart. |
| An **M** next to `DollarGuru.entitlements`, or Sign in with Apple / App Groups missing from Signing & Capabilities | An old checkout's `xcodegen` rewrote it | `git checkout -- ios/DollarGuru/DollarGuru.entitlements && git pull && cd ios && xcodegen generate`. |
| `git status` shows ` D ios/Config/Local.xcconfig.example` | The example was `mv`'d instead of copied | `git checkout -- ios/Config/Local.xcconfig.example ios/Config/Release.local.xcconfig.example`. |
| `M ios/Packages/DGKit/Package.resolved` | Xcode resolved a dependency differently | `git checkout -- ios/Packages/DGKit/Package.resolved`. If it comes back after every build, commit it through a PR. |
| `M ios/Config/Shared.xcconfig` | The build number was put there | `git restore ios/Config/Shared.xcconfig`; use `Local.xcconfig` ([routine-update.md](routine-update.md) §4.2). |
| Version and Build empty in the General tab, or `Assets` missing from the sidebar | The project wasn't regenerated after a pull | Quit Xcode, `cd ios && xcodegen generate && open DollarGuru.xcodeproj`. |
| Xcode offers "Update to recommended settings" | Xcode suggests changes to the generated project | Ignore it. Don't click. |
| A build in the Report navigator ran on **Xcode Cloud** and failed (`DollarGuru.xcodeproj` missing) | Xcode Cloud was started by accident. It can't work: the project is generated on your Mac. | Delete the workflow (App Store Connect → DollarGuru → Xcode Cloud → Manage Workflows). Remove the Xcode Cloud GitHub app's access to the repo (github.com → Settings → Applications). |
| DGKit tests: `Value of type 'Client' has no member '<operation>'` | A new API operation isn't in the client generator's list | Developer fix: add it to the OpenAPI generator config in DGKit (as PR 26 did), through a PR. |
| DGKit tests: `does not match reference` on many screens | Xcode or the simulator changed major version | Re-record ([ios-release.md](ios-release.md) §3). |
| DGKit tests: only a new screen fails with "recorded snapshot" | First run for a new screen | Run again. Commit the new PNGs through a PR. |
| `Unable to find a destination matching … iPhone 17` | That simulator isn't installed | `xcrun simctl list devices available \| grep iPhone`, or re-run the `-downloadPlatform iOS` admin step. |

## TestFlight uploads

| You see | Why | Fix |
|---|---|---|
| Upload rejected: missing app icon / `CFBundleIconName` | The project wasn't regenerated after the icon was added | Quit Xcode, `xcodegen generate`, reopen, Archive again (the same build number is fine: nothing was accepted). |
| "The bundle version must be higher than the previously uploaded version" | Build number reused | Raise it ([routine-update.md](routine-update.md) §4.2), `xcodegen generate`, Archive again. |
| Product → Archive is greyed out | The destination is a simulator | Pick **Any iOS Device (arm64)**. |
| Distribute asks for an Apple Distribution certificate | First upload from this Mac | Allow it. On a new Mac this is normal, and you can revoke the old Mac's certificate on developer.apple.com. |
| Build shows **Missing Compliance** | Apple wants the export-compliance answer | Click it → *None of the algorithms mentioned above*. |

## GitHub and CI

| You see | Why | Fix |
|---|---|---|
| Every Actions job fails at once: "recent account payments have failed or your spending limit needs to be increased" | Actions minutes or billing | github.com/settings/billing → payment method or Actions spending limit. Meanwhile check PRs on the Mac ([routine-update.md](routine-update.md) §1). |
| `git pull` asks for a password, or says authentication failed | The fine-grained token expired | Make a new one ([mac-server-setup.md](mac-server-setup.md) §2) and paste it as the password. |

## Backups and alerts

| You see | Why | Fix |
|---|---|---|
| Healthchecks.io: `dollarguru-stack` is down | The Mac is off, asleep or logged out, or the stack is down | [restart-and-recovery.md](restart-and-recovery.md). |
| Healthchecks.io: `dollarguru-backup` late or failed | The Mac was off at 03:30 and hasn't woken, or the backup failed | `make ops-status`, then `make backup`. Read `~/Library/Logs/DollarGuru/ca.dollarguru.backup.log`. |
| `Restore drill FAILED` | See the check name in the output | [backup-and-restore.md](backup-and-restore.md) "A failed drill". |
| `the recovery-kit identity does not open the backed-up vault` | The Keychain key and the vault have drifted | Stop and investigate before the next backup ages out ([recovery-kit.md](recovery-kit.md)). |
