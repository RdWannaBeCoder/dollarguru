# Runbooks: what to do when

These are the owner's step-by-step guides for running DollarGuru on a Mac and putting the app on
iPhones. Run every command in **Terminal, as your everyday macOS user** (it doesn't need to be an
admin), from the repo folder unless a step says otherwise. Only the one-time steps marked
**(admin once)** need an admin's password.

## Pick your situation

| When… | Follow | Time |
|---|---|---|
| I merged code changes and want them live (server and/or app) | [routine-update.md](routine-update.md) | 10–30 min |
| I'm setting up the server on a Mac for the first time | [mac-server-setup.md](mac-server-setup.md), then [ios-release.md](ios-release.md) | 2–3 h |
| I'm moving to a new or replacement Mac (old one still works) | [mac-server-setup.md](mac-server-setup.md) §1–§6, then [host-migration.md](host-migration.md), then [ios-release.md](ios-release.md) §1 | 2–3 h |
| My Mac died, was lost or was wiped | [host-migration.md](host-migration.md) "Old Mac is gone" | 2–3 h |
| I got a new iPhone, or someone in the household needs the app | [iphone-setup.md](iphone-setup.md) | 15 min |
| The Mac restarted, lost power, or the app says "Offline" | [restart-and-recovery.md](restart-and-recovery.md) | 5 min |
| A command printed an error, or something looks wrong | [troubleshooting.md](troubleshooting.md) | |
| I need to restore data, check backups or run a drill | [backup-and-restore.md](backup-and-restore.md) | |
| I want backups off the Mac (external drive or S3) | [backup-and-restore.md](backup-and-restore.md) §"Copies off the Mac", [backup-offsite-s3.md](backup-offsite-s3.md) | 15 min |
| I lost the recovery kit, or need to rotate keys | [recovery-kit.md](recovery-kit.md) | |
| I want to use the web console | [console.md](console.md) | |
| A bank connection says "needs attention", or I changed how an adapter reads data | [connections.md](connections.md) | 5 min |
| I want to import a bank statement file, or track an account by hand | [imports.md](imports.md) | 5 min |
| I want to know how transactions got their categories, or to run categorization again | [categorization.md](categorization.md) | 5 min |
| A budget number looks wrong, or I want to know what a budget counts | [budgets.md](budgets.md) | 5 min |
| I want to choose who in the household sees an account, or fix who owns it | [household.md](household.md) | 5 min |
| I want to connect a bank through Plaid, or Plaid says the free connection limit is reached | [plaid.md](plaid.md) | 15 min |

## The pieces, and where each one lives

| Piece | Where | Made by |
|---|---|---|
| The code | `~/src/dollarguru` (a git clone of `RdWannaBeCoder/dollarguru`) | `git clone` |
| Host profile (shared settings) | `infra/hosts/mac.env` (committed: never edit it for one machine) | the repo |
| Machine-only server settings | `infra/hosts/mac.local.env` (git-ignored): tailnet name, Apple Team ID, bundle id, optional backup drive | you, with `printf` (mac-server-setup.md §5) |
| Which profile this Mac uses | `.dg-host` in the repo (git-ignored) | `make host-setup HOST=mac` |
| Machine-only iOS settings | `ios/Config/Local.xcconfig` (Team ID, build number) and `ios/Config/Release.local.xcconfig` (server URL), both git-ignored | you, with `printf` (ios-release.md §1.5) |
| Server data, vault and deploy state | `~/Library/DollarGuru/` (`vault/`, `deploy/`) plus Docker volumes `dollarguru-prod_*` | `make secrets-init`, `make prod-deploy` |
| Nightly backups | `~/Library/DollarGuru/backup/restic` (encrypted) | the 03:30 LaunchAgent |
| Vault key | macOS Keychain item `ca.dollarguru.vault` | `make secrets-init` |
| Recovery kit (vault key + restic password) | your password manager, note "DollarGuru recovery kit" | printed once by `make secrets-init` |
| Background jobs | `~/Library/LaunchAgents/ca.dollarguru.*.plist`, logs in `~/Library/Logs/DollarGuru/` | `make host-setup HOST=mac` |
| Server address | `https://dollarguru.<tailnet>.ts.net` (your tailnet name is on login.tailscale.com/admin/dns) | the stack's own Tailscale node |

Never commit `mac.local.env`, `Local.xcconfig`, `Release.local.xcconfig` or `.dg-host`. They are
git-ignored on purpose, and `make prod-deploy` ignores them when it checks for a clean checkout.

## Ground rules

- **Production runs exactly a commit.** `make prod-deploy` builds the server images from your
  checkout and refuses if `git status --short` shows anything. Change code through a branch and a
  PR, merge on GitHub, then `git pull` on the Mac.
- **Never run `make stack-test` on the server Mac.** It uses the production project name and
  deletes its volumes when it finishes. It now refuses to run when the production database exists.
- **`make migrate`, `make dev` and `make refdata` are for the dev database.** In production,
  `make prod-deploy` runs the migrations and reference data for you.
- **CI minutes are limited** (macOS minutes count 10×). Before merging, you can run the same checks
  on the Mac: routine-update.md §1.

`make help` lists every target with a one-line description.
