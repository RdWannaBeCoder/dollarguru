# Runbook · After code changes: check, redeploy the server, ship a new app build

Use this every time PRs are merged and you want them live. The usual flow:

1. (Optional, recommended while CI minutes are short) check the PR on the Mac before merging: §1.
2. Merge the PR on GitHub.
3. See what changed and pick the steps: §2.
4. Server changed → redeploy: §3. App changed → new TestFlight build: §4.
5. If both changed, **deploy the server first**, then upload the app. API changes are kept
   backward compatible (`make openapi-check` blocks breaking ones), so the app already on phones
   keeps working while the new build processes.

All commands run from `~/src/dollarguru` as your everyday user.

## 1. Check a PR on the Mac (when CI can't run)

GitHub Actions minutes are limited, and macOS minutes count 10×. These commands run the same checks
on the Mac.

**One-time: install uv in `~/.local`** (pinned release, checksum computed 2026-12-14 from the
GitHub release; the `shasum` line must print `OK`):
```bash
mkdir -p ~/.local/bin ~/.cache/dg-tools && cd ~/.cache/dg-tools
curl -fsSLo uv.tar.gz https://github.com/astral-sh/uv/releases/download/0.11.32/uv-aarch64-apple-darwin.tar.gz
shasum -a 256 -c <<'SUMS'
ed336d0ba49db8ef89b2b41fffa372ce63bd032f22a56f001c265891aec32829  uv.tar.gz
SUMS
tar xzf uv.tar.gz && cp uv-aarch64-apple-darwin/uv uv-aarch64-apple-darwin/uvx ~/.local/bin/
uv --version                                  # uv 0.11.32
cd ~/src/dollarguru && uv sync --locked       # Python 3.14 and the tools, inside ~/.local and .venv
```

**Check a PR's branch**, then come back to `main`. The deploy only ever runs from a clean `main`:
```bash
cd ~/src/dollarguru
git fetch origin && git switch --detach origin/<pr-branch>
make check                     # lint, types, architecture, unit and integration tests, OpenAPI
# if the PR touches ios/: the DGKit tests in ios-release.md §3
git switch main
```
`make check` needs Docker running (the integration tests start a throwaway Postgres; they don't
touch the production stack). The first run takes several minutes. **Never** run `make stack-test`
on this Mac: it would delete the production database, and it now refuses to run here.

## 2. What changed, and what to run

See what the pull will bring in before you pull:
```bash
cd ~/src/dollarguru && git switch main && git fetch origin
git log --oneline HEAD..origin/main
git diff --stat HEAD origin/main -- backend Dockerfile pyproject.toml uv.lock infra ios openapi
```

| Changed paths | Run |
|---|---|
| `backend/`, `Dockerfile`, `pyproject.toml`, `uv.lock`, `infra/compose.prod.yaml`, `infra/postgres/`, `infra/tailscale/` | §3 server redeploy |
| `infra/secrets-manifest.yaml` (a new secret) | `make secrets-set NAME=<new name>` first (the PR says which), then §3 |
| `infra/hosts/macos/` (LaunchAgents) or `infra/hosts/mac.env` | `make host-setup HOST=mac`, then `make prod-up` |
| The `postgres:` image's **major** version in `infra/compose.prod.yaml` | Not §3: [backup-and-restore.md](backup-and-restore.md) "Upgrading Postgres". `prod-deploy` stops safely if you forget. |
| `ios/` | §4 new app build |
| `openapi/openapi.json` | Usually both: §3, then §4 |
| Only `docs/`, `.github/`, `CHANGELOG.md` | Nothing. Just `git pull`. |
| You edited `infra/hosts/mac.local.env` | `make prod-up` (containers are recreated with the new settings) |

When unsure, run §3: a deploy of unchanged code is harmless, it just takes a backup and restarts.

## 3. Redeploy the server

```bash
cd ~/src/dollarguru
git switch main && git pull
git status --short            # must print nothing; see "Uncommitted changes" below if it does
make prod-deploy
make ops-status
```
`prod-deploy`:
1. builds the two images from this commit (a minute or two when cached),
2. checks the Postgres version and that Tailscale can log in,
3. takes a **pre-deploy backup** (the deploy stops, changing nothing, if that fails),
4. stops the worker and dispatcher, runs the **migrations and reference data**, then starts everything,
5. if anything isn't healthy within 3 minutes, **rolls back** to the previous images and schema.

It ends with `==> deployed dollarguru-app:local-<id> (schema <revision>)`. Then `ops-status` should
show every container `Up` (healthy where it has a check), `tailscale` `Up` and not `Restarting`, and
a new `deploy ok` row. Finally, on the iPhone (Tailscale on): Safari →
`https://dollarguru.<tailnet>.ts.net/readyz` → `"status":"ready"`, then pull to refresh in the app.

There is no separate migrate step in production. `make migrate` is for the dev database only.

**Go back to the previous version** if the new one misbehaves after a successful deploy:
```bash
make prod-rollback            # previous images; the schema is downgraded first
make ops-status
```
Then fix forward with a new PR. If the problem is the data itself, see
[backup-and-restore.md](backup-and-restore.md) (the pre-deploy backup is the newest snapshot).

**Uncommitted changes.** `prod-deploy` refuses when `git status --short` lists anything, so
production always matches a commit. Git-ignored files (`mac.local.env`, `Local.xcconfig`,
`.dg-host`) don't count. Typical causes:
- `M ios/Config/Shared.xcconfig`: put the build number in `Local.xcconfig` instead, then
  `git restore ios/Config/Shared.xcconfig`.
- `?? …/__Snapshots__/….png`: new snapshot images. Commit them through a PR (§5), or remove them.
- Anything you edited by mistake: `git restore <file>` (tracked) or `rm <file>` (untracked).

## 4. Ship a new app build (TestFlight)

### 4.1 Pull and regenerate
Quit Xcode (⌘Q), then:
```bash
cd ~/src/dollarguru && git switch main && git pull && git status --short   # prints nothing
cd ios && xcodegen generate
```
Always regenerate after a pull. New files (screens, icons, assets) only enter the Xcode project
when `xcodegen generate` runs. A missing app icon on upload was exactly this.

### 4.2 Raise the build number
Every upload needs a build number higher than the last one App Store Connect has seen. It lives in
the git-ignored `Local.xcconfig`. Never put it in `Shared.xcconfig`, which would make the deploy
refuse. This raises it by one and keeps your Team ID line:
```bash
cd ~/src/dollarguru/ios/Config
cur=$(sed -n 's/^CURRENT_PROJECT_VERSION *= *//p' Local.xcconfig); echo "last: ${cur:-1}"
next=$(( ${cur:-1} + 1 ))
{ grep -v '^CURRENT_PROJECT_VERSION' Local.xcconfig; echo "CURRENT_PROJECT_VERSION = $next"; } > Local.xcconfig.new \
  && mv Local.xcconfig.new Local.xcconfig
cat Local.xcconfig          # DEVELOPMENT_TEAM = … and CURRENT_PROJECT_VERSION = <next>
cd .. && xcodegen generate
```
If App Store Connect already shows a higher build than `last` (for example after setting up a new
Mac), set it directly: `next=<that number + 1>` and run the last three lines. The version number
(0.1.0) changes only through a committed PR that edits `MARKETING_VERSION` in `Shared.xcconfig`.

### 4.3 Test, archive, upload
```bash
cd ~/src/dollarguru/ios/Packages/DGKit
xcodebuild test -scheme DGKit-Package -destination 'platform=iOS Simulator,name=iPhone 17' \
  -skipPackagePluginValidation -skipMacroValidation CODE_SIGNING_ALLOWED=NO 2>&1 | tail -40
cd ../.. && open DollarGuru.xcodeproj
```
The tests must end with `** TEST SUCCEEDED **`. If only snapshot tests fail because a PR added a
screen, see [ios-release.md](ios-release.md) §3.

Then in Xcode: destination **Any iOS Device (arm64)** → **Product → Archive** → Organizer **Distribute
App** → **TestFlight Internal Only** → **Distribute**. Wait for Apple's email (5–30 minutes), answer
*Missing Compliance* if shown, and tap **Update** in the TestFlight app. The details are in
[ios-release.md](ios-release.md) §2.

## 5. Committing something from the Mac (snapshot images, a quick fix)

Never commit on `main` on the Mac. Use a branch and a PR, then come back to `main`:
```bash
cd ~/src/dollarguru
git switch main && git pull
git switch -c <short-topic-name>
git add <the files>            # e.g. ios/Packages/DGKit/Tests/DGFeaturesTests/__Snapshots__
git commit -m "test(ios): record <screen> snapshots"
git push -u origin <short-topic-name>
```
Open the PR from the link git prints and merge it on GitHub. Then:
```bash
git switch main && git pull && git status --short     # prints nothing: ready to deploy
```

## 6. Regular checks

| How often | Run | Look for |
|---|---|---|
| After each deploy | `make ops-status` | all `Up`, `deploy ok` |
| Weekly | `make ops-status` | a `backup ok` within the last day, `catch_up ok` |
| Monthly | nothing: the drill runs itself on the 1st. `make ops-status` | `drill ok` this month (run `make drill` by hand if not) |
| Every few months | `make backup-verify READ_DATA=5%` | no errors |
| When an alert email or ntfy push arrives | [troubleshooting.md](troubleshooting.md) | |
