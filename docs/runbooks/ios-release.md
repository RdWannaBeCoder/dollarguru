# Runbook · iOS builds and TestFlight (M0.7)

The app is `ios/` (XcodeGen `project.yml` + local package `ios/Packages/DGKit`). CI builds and tests
it unsigned; **signing and uploads happen only on your Mac, with your Apple ID** (no App Store
Connect key in the repo or CI). Bundle id `app.dollarguru.ios`, App Group `group.dollarguru.app`.

## One-time setup

1. **Apple Developer Program** (paid, Individual). Note your Team ID (developer.apple.com → Membership).
2. **Identifiers** (developer.apple.com → Certificates, IDs & Profiles → Identifiers):
   - App ID `app.dollarguru.ios` with capabilities **Sign in with Apple**, **App Attest**, **App Groups**.
   - App Group `group.dollarguru.app`, assigned to the App ID.
3. **App Store Connect** → Apps → New App: iOS, name DollarGuru, bundle id `app.dollarguru.ios`,
   SKU `dollarguru-ios`. TestFlight → Internal Testing: add your household's Apple IDs.
4. **Mac tools.** Everything below runs as your everyday macOS user, which need not be an
   admin. Only step 4a touches the system, because Xcode's device and simulator services are
   system-wide; it needs an admin's name and password once.
   - **4a. One-time admin step** (in Terminal, as your user; `su` asks for the admin's password,
     `sudo` asks again):
     ```bash
     su <admin-short-name> -c 'sudo xcode-select -s /Applications/Xcode.app/Contents/Developer \
       && sudo xcodebuild -license accept && sudo xcodebuild -runFirstLaunch \
       && sudo xcodebuild -downloadPlatform iOS \
       && sudo dseditgroup -o edit -a '"$USER"' -t user _developer'
     ```
     Point the Mac at full Xcode (if the Command Line Tools were installed first, `xcodebuild`
     otherwise fails with "requires Xcode, but active developer directory ... is a command line
     tools instance"), then the license, first-launch components, the iOS platform (SDK + simulator), and membership of
     `_developer` so Xcode can run builds on your phone without asking for an admin. Repeat the
     first three after a major Xcode update.
   - **4b. XcodeGen and SwiftLint in your home folder** (no Homebrew, which needs an admin).
     Pinned versions, checked against these SHA-256 sums (computed 2026-12-14 from the GitHub releases):
     ```bash
     mkdir -p ~/.local/bin ~/.cache/dg-tools && cd ~/.cache/dg-tools
     curl -fsSLo xcodegen.zip https://github.com/yonaskolb/XcodeGen/releases/download/2.49.1/xcodegen.zip
     curl -fsSLo swiftlint.zip https://github.com/realm/SwiftLint/releases/download/0.65.1/portable_swiftlint.zip
     shasum -a 256 -c <<'SUMS'
     85a9fc411a8d0c1679093b9cd56f6cc4d6b360758eb8a0819cc730e10730f63b  xcodegen.zip
     c1e429b0599cf1b516f369a2d9ec04eaf0e436f3c12b637df8851fa52ff694d0  swiftlint.zip
     SUMS
     unzip -oq xcodegen.zip && ./xcodegen/install.sh ~/.local   # bin/ + share/xcodegen presets
     unzip -oq swiftlint.zip swiftlint -d ~/.local/bin
     grep -q '.local/bin' ~/.zprofile 2>/dev/null || echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zprofile
     export PATH="$HOME/.local/bin:$PATH"; xcodegen --version; swiftlint version
     ```
   - **4c. Apple ID in Xcode:** Xcode → Settings → Accounts → + → Apple ID. Signing certificates
     and profiles then live in your user's keychain and `~/Library`, created automatically
     (`CODE_SIGN_STYLE: Automatic`).
   - **4d. The repo:** `git` comes with Xcode. Clone into your home folder, e.g.
     `git clone https://github.com/RdWannaBeCoder/dollarguru.git ~/src/dollarguru`. For the password
     use a fine-grained GitHub token limited to this repository (Contents: read and write); git
     keeps it in your user's keychain.
5. **Local config** (both git-ignored):
   - `cp ios/Config/Local.xcconfig.example ios/Config/Local.xcconfig` and set `DEVELOPMENT_TEAM`.
   - `cp ios/Config/Release.local.xcconfig.example ios/Config/Release.local.xcconfig` and set
     `DG_SERVER_URL` to your M0.6 tailnet URL (`https://dollarguru.<tailnet>.ts.net`).
6. **Server config:** `DG_APPLE_TEAM_ID=<Team ID>` and `DG_APPLE_BUNDLE_ID=app.dollarguru.ios` in the
   server's secrets/env (M0.4). App Attest verification uses both.

## Everyday

```bash
cd ios && xcodegen generate && open DollarGuru.xcodeproj
```

- **Simulator against `make dev`:** run the `DollarGuru` scheme (Debug). The simulator has no App
  Attest, so it registers a software key, which the server accepts only with `DG_ENV=dev`.
- **Tests:** `cd ios/Packages/DGKit && xcodebuild test -scheme DGKit-Package -destination 'platform=iOS Simulator,name=iPhone 17'`.
  Snapshot references are recorded on the first run; review the PNGs in `Tests/DGFeaturesTests/__Snapshots__/` and commit them.
  The references are tied to one toolchain: **Xcode 27.2 with the iOS 27.2 iPhone 17 simulator** (CI selects Xcode 27).
  After a major Xcode or iOS upgrade every snapshot fails on font rendering: delete the PNGs, run the tests twice
  (record, then pass), review the images and commit them together with the CI Xcode change.
- **Design tokens:** edit `ios/tokens.json`, then `python3 ios/tools/gen_tokens.py` (fails on a WCAG AA miss).

## TestFlight upload

1. Version and build come from `ios/Config/Shared.xcconfig` (0.1.0, build 1). For every later
   upload set a higher `CURRENT_PROJECT_VERSION = <n>` in `ios/Config/Local.xcconfig`, then
   `xcodegen generate` (edits in Xcode's General tab are lost on the next generate).
2. Select *Any iOS Device (arm64)*, Product → **Archive** (Release: App Attest `production`, your tailnet URL).
3. Organizer → **Distribute App** → TestFlight Internal Only → Upload.
4. Encryption export: the app declares `ITSAppUsesNonExemptEncryption = NO` (HTTPS only).
5. Install from the TestFlight app on each iPhone. The phone needs the Tailscale app connected to reach the server.

## If something goes wrong

- *Sign-in fails with an attestation error:* the server's `DG_APPLE_TEAM_ID`/`DG_APPLE_BUNDLE_ID` do not
  match the build, or a Debug (development App Attest) build talks to a production server.
- *"Face ID changed" and back at Sign in with Apple:* expected after enrolling a new face (the
  refresh token is bound to the current Face ID set).
- *Home shows "Offline" on the phone:* Tailscale is off, or the server is down (`/readyz`).
- *App asks to sync from scratch after a server restore:* expected; the server's sync epoch changed.

Automating uploads (App Store Connect API key in `SecretStore`, fastlane or Xcode Cloud) is tracked
in docs/07 (Distribution Gate).
