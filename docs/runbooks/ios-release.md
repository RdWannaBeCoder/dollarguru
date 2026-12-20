# Runbook · iOS: Mac setup for Xcode, and TestFlight uploads

The app lives in `ios/` (XcodeGen `project.yml` plus the local package `ios/Packages/DGKit`). The
Xcode project `ios/DollarGuru.xcodeproj` is **generated** and never committed: run
`xcodegen generate` after every `git pull`. CI builds and tests the app unsigned. **Signing and
uploads happen only on your Mac, with your Apple ID.** There is no App Store Connect key in the
repo or CI, and Xcode Cloud is not used.

Fixed values: bundle id `app.dollarguru.ios`, App Group `group.dollarguru.app`, App Store Connect
SKU `dollarguru-ios`. The version (`MARKETING_VERSION`, now 0.1.0) is in the committed
`ios/Config/Shared.xcconfig`. **Don't edit `Shared.xcconfig` on the Mac.** Your build number goes in
the git-ignored `ios/Config/Local.xcconfig`. Last upload: **0.1.0 (2)**, on 2026-12-14.

- New Mac (or a wiped one): §1, then §2 for the first upload.
- After code changes: [routine-update.md](routine-update.md) §3, which uses §2 here.
- New iPhone or tester: [iphone-setup.md](iphone-setup.md).

## 0. One time per Apple account (done 2026-12-13/14, here for reference)

1. **Apple Developer Program**, paid, Individual. Team ID: developer.apple.com → Account →
   Membership details.
2. **Identifiers** (developer.apple.com → Certificates, IDs & Profiles → Identifiers):
   - App ID `app.dollarguru.ios` with **Sign in with Apple**, **App Attest** and **App Groups**.
   - App Group `group.dollarguru.app`, assigned to the App ID.
3. **App Store Connect** → Apps → + New App: iOS, name DollarGuru, bundle id `app.dollarguru.ios`,
   SKU `dollarguru-ios`, User Access **Full Access**.
4. **TestFlight internal group:** App Store Connect → Apps → DollarGuru → TestFlight → **+** next to
   Internal Testing → name it `Household`, tick **Enable automatic distribution** → Create → add
   yourself. New builds then reach the group as soon as Apple finishes processing them.

## 1. One time per Mac

Everything below runs as your everyday macOS user. Only 1.1 touches the system, because Xcode's
device and simulator services are system-wide.

**Before you start:** Xcode installed from the App Store at `/Applications/Xcode.app`, and the repo cloned at `~/src/dollarguru` ([mac-server-setup.md](mac-server-setup.md) §2).

### 1.1 Xcode first-launch setup (admin once)

`su` asks for the admin's password, then `sudo` asks again. The iOS download is several GB:
```bash
su <admin-short-name> -c 'sudo xcode-select -s /Applications/Xcode.app/Contents/Developer \
  && sudo xcodebuild -license accept && sudo xcodebuild -runFirstLaunch \
  && sudo xcodebuild -downloadPlatform iOS \
  && sudo dseditgroup -o edit -a '"$USER"' -t user _developer'
```
This points the Mac at full Xcode (without it, `xcodebuild` fails with "requires Xcode, but active
developer directory … is a command line tools instance"), accepts the license, installs the
first-launch components and the iOS platform, and adds you to `_developer` so Xcode can build to
your phone without an admin prompt. **Run it again after every major Xcode update** (for example
27 → 28). Check:
```bash
xcodebuild -version                       # Xcode 27.2 (or newer)
xcrun simctl list runtimes | grep iOS     # an iOS 27.x runtime
```

### 1.2 XcodeGen and SwiftLint in `~/.local` (no Homebrew, which needs an admin)

Pinned versions, checked against these SHA-256 sums (computed 2026-12-14 from the GitHub releases).
The `shasum` line must print `OK` for both files:
```bash
mkdir -p ~/.local/bin ~/.cache/dg-tools && cd ~/.cache/dg-tools
curl -fsSLo xcodegen.zip https://github.com/yonaskolb/XcodeGen/releases/download/2.49.1/xcodegen.zip
curl -fsSLo swiftlint.zip https://github.com/realm/SwiftLint/releases/download/0.65.1/portable_swiftlint.zip
shasum -a 256 -c <<'SUMS'
85a9fc411a8d0c1679093b9cd56f6cc4d6b360758eb8a0819cc730e10730f63b  xcodegen.zip
c1e429b0599cf1b516f369a2d9ec04eaf0e436f3c12b637df8851fa52ff694d0  swiftlint.zip
SUMS
unzip -oq xcodegen.zip && ./xcodegen/install.sh ~/.local
unzip -oq swiftlint.zip swiftlint -d ~/.local/bin
grep -q '.local/bin' ~/.zprofile 2>/dev/null || echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zprofile
export PATH="$HOME/.local/bin:$PATH"; xcodegen --version; swiftlint version   # 2.49.1, 0.65.1
```

### 1.3 Your Apple ID in Xcode

Xcode → Settings… → **Accounts** → **+** → Apple Account → sign in with the developer account. Xcode
creates the signing certificates and keeps them in your login Keychain.

### 1.4 Register your iPhone (once per phone that runs builds from Xcode)

Apple only issues a development profile once the team has a registered device. TestFlight installs
don't need this, but Xcode won't finish signing without one:
1. Plug the iPhone in with a cable, unlock it, tap **Trust**.
2. On the iPhone: Settings → Privacy & Security → **Developer Mode** on, restart when asked.
3. In Xcode, open the project (1.5), click the run destination in the top bar and pick your iPhone.

### 1.5 Local config files (git-ignored)

Put your Team ID, the next build number and your tailnet name in the first three lines, then
paste all of it. The `printf` lines **write** the two files (don't paste these lines into the files):
```bash
TEAM_ID=AB12CD34EF
BUILD=3                      # one more than the last upload in App Store Connect → TestFlight
TAILNET=tail1a2b3c.ts.net
cd ~/src/dollarguru/ios
printf 'DEVELOPMENT_TEAM = %s\nCURRENT_PROJECT_VERSION = %s\n' "$TEAM_ID" "$BUILD" > Config/Local.xcconfig
printf 'DG_SERVER_URL = https:/$()/dollarguru.%s\n' "$TAILNET" > Config/Release.local.xcconfig
cat Config/Local.xcconfig Config/Release.local.xcconfig
xcodegen generate && open DollarGuru.xcodeproj
```
Keep the odd `/$()/` exactly as written: xcconfig files treat `//` as the start of a comment, and
`$()` (an empty variable) splits the slashes. The app still gets `https://dollarguru.<tailnet>`.
Use `cp`, never `mv`, if you ever start from the `.example` files, so they stay in git.

### 1.6 Check signing

In Xcode, click **DollarGuru** at the top of the left sidebar → target **DollarGuru** → **Signing &
Capabilities**. You should see:
- Team: your name (Personal Team is wrong: pick the paid team).
- Bundle Identifier `app.dollarguru.ios`, Signing Certificate *Apple Development*, no red errors.
- Capabilities: **Sign in with Apple**, **App Groups** (`group.dollarguru.app`) and **App Attest**.

`git status --short` from the repo root must print nothing. If it lists the entitlements file,
`Package.resolved` or a `.example` file, see [troubleshooting.md](troubleshooting.md) §Xcode.

If Xcode offers **Update to recommended settings**, don't click it. It edits the generated
project, and the next `xcodegen generate` throws the change away.

## 2. Upload a build to TestFlight

1. **Clean, current checkout and a new build number.**
   ```bash
   cd ~/src/dollarguru && git switch main && git pull && git status --short   # prints nothing
   grep CURRENT_PROJECT_VERSION ios/Config/Local.xcconfig                      # the number you'll upload
   ```
   It must be higher than every build already uploaded for this version (App Store Connect →
   DollarGuru → TestFlight lists them). To raise it, see [routine-update.md](routine-update.md) §3.2.
2. **Regenerate and open.** Quit Xcode first (⌘Q), so it picks up new files such as icons:
   ```bash
   cd ios && xcodegen generate && open DollarGuru.xcodeproj
   ```
3. **Destination:** in the bar at the top centre of the Xcode window, click the device name right of
   "DollarGuru ›" and choose **Any iOS Device (arm64)** (under "iOS Device").
4. **Archive:** in the Mac menu bar, **Product → Archive**. It's greyed out until step 3 is done. This
   builds the Release configuration: production App Attest and your tailnet URL. When it finishes,
   the **Organizer** window opens with the new archive selected. Check its version and build number.
5. **Distribute:** click **Distribute App** → **TestFlight Internal Only** → **Distribute**. If Xcode asks
   to create an *Apple Distribution* certificate, allow it. The upload ends with "Uploaded".
6. **Processing:** Apple processes the build in 5–30 minutes and emails you. Watch App Store
   Connect → DollarGuru → TestFlight: the build shows *Processing*, then *Ready to Submit* / testing.
   - If it shows **Missing Compliance**, click it and answer the encryption question with *None of
     the algorithms mentioned above*: the app only uses Apple's standard HTTPS.
   - Internal builds need no App Review. With automatic distribution, the `Household` group gets it
     straight away; otherwise open the group → Builds → **+** and add it.
7. **Install:** on each iPhone open the **TestFlight** app → DollarGuru → **Update** (pull down to
   refresh if the button isn't there yet). Check the version in TestFlight matches.

If Apple rejects the upload, the Organizer shows why: [troubleshooting.md](troubleshooting.md) §TestFlight.

## 3. Tests on the Mac

Run these before an upload when the change touched `ios/`, especially while CI minutes are short:
```bash
cd ~/src/dollarguru/ios/Packages/DGKit
xcodebuild test -scheme DGKit-Package -destination 'platform=iOS Simulator,name=iPhone 17' \
  -skipPackagePluginValidation -skipMacroValidation CODE_SIGNING_ALLOWED=NO 2>&1 | tail -40
```
It must end with `** TEST SUCCEEDED **`. Or in Xcode: File → Open… → the `ios/Packages/DGKit`
folder → scheme **DGKit-Package**, destination an iPhone 17 simulator → ⌘U.

**Snapshot tests** compare each screen with PNGs in
`ios/Packages/DGKit/Tests/DGFeaturesTests/__Snapshots__/ScreenSnapshotTests/`. They are recorded with
**Xcode 27.2 and the iOS 27.2 iPhone 17 simulator** on this Mac. CI selects Xcode 27 to match; while
GitHub's hosted runner has no Xcode 27, CI builds and runs the other tests with its newest Xcode and
skips the snapshot suite (with a warning), so run the tests on this Mac before merging an iOS PR.
- A **new screen** records its PNGs on the first run, which is reported as a failure. Run again, it
  passes. Look at the new PNGs, then commit them in a PR (routine-update.md §4).
- After a **major Xcode or iOS upgrade**, every snapshot fails on font rendering. Re-record all:
  ```bash
  cd ~/src/dollarguru && git switch main && git pull && git switch -c ios-snapshots-xcode<version>
  rm ios/Packages/DGKit/Tests/DGFeaturesTests/__Snapshots__/ScreenSnapshotTests/*.png
  # run the xcodebuild test command above twice: the first records and fails, the second passes
  git add ios/Packages/DGKit/Tests/DGFeaturesTests/__Snapshots__
  git commit -m "test(ios): re-record snapshots with Xcode <version>"
  git push -u origin HEAD
  ```
  Open the PR from the link git prints. The CI Xcode selection in `.github/workflows/ios.yml` must
  change in the same PR, and this section's version line too.

**Simulator against a dev server:** run `make dev` and the API locally, then run the `DollarGuru`
scheme (Debug) on a simulator. The simulator has no App Attest, so it registers a software key,
which only a server with `DG_ENV=dev` accepts.

**Design tokens:** edit `ios/tokens.json`, then `python3 ios/tools/gen_tokens.py` (it fails on a
WCAG AA contrast miss).

## Later

Automating uploads (an App Store Connect API key in `SecretStore`, fastlane) is tracked in docs/07
(Distribution Gate).
