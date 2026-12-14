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
4. **Mac tools:** Xcode 26 (App Store), then `brew install xcodegen swiftlint`.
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
- **Design tokens:** edit `ios/tokens.json`, then `python3 ios/tools/gen_tokens.py` (fails on a WCAG AA miss).

## TestFlight upload

1. Bump the build number (Xcode → target → General → Build).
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
