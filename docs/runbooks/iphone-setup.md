# Runbook · Put DollarGuru on an iPhone (new phone, or a household member)

An iPhone needs three things: **Tailscale** (the only way to reach the server), **TestFlight**
(how the app is installed) and a **Sign in with Apple** to DollarGuru. About 15 minutes.

- **Your own new or replacement iPhone:** §1, §2, §3, then §4 for the old phone.
- **Someone else in the household:** §5 first (accounts you create for them), then they do §1–§3 on
  their phone. Read the note in §5 before they sign in.

The server address is `https://dollarguru.<tailnet>.ts.net`. Your tailnet name is on
login.tailscale.com/admin/dns ("Tailnet name").

## 1. Tailscale

1. App Store → install **Tailscale**.
2. Open it → **Log in** with the same login (Apple, Google, …) that owns your tailnet. A household
   member uses their own login from the invite (§5.1).
3. Allow the VPN configuration when iOS asks, then turn the toggle **on**.
4. Check: in Safari open `https://dollarguru.<tailnet>.ts.net/readyz`. It should show
   `{"status":"ready",...}`. If not, see [troubleshooting.md](troubleshooting.md) §Server.

Tailscale has to be connected whenever the app talks to the server. In the Tailscale app's
settings you can turn on **VPN On Demand** so it reconnects by itself.

## 2. TestFlight and the app

1. App Store → install **TestFlight**.
2. Open the TestFlight invitation email on the iPhone → **View in TestFlight**, or just open TestFlight
   signed in with the Apple ID that is the tester. DollarGuru appears in the list.
3. Tap **Install** (or **Update**). The build number shown should be the latest upload.

Not in the list? The Apple ID isn't an internal tester yet (§5.2), or the latest build is still
processing or wasn't added to the `Household` group ([ios-release.md](ios-release.md) §2.6).

## 3. Sign in

1. Open DollarGuru → **Sign in with Apple** → confirm with Face ID.
2. Allow Face ID for DollarGuru when asked. The app locks again after 60 seconds in the background,
   and if Face ID fails you sign in with Apple again (no passcode fallback, by design).
3. What you should see:
   - **Your existing account** on a new phone: straight to Home with your household and the
     USD/CAD rate.
   - **A brand-new user:** **Set up your household** → household name and your name → Create →
     Home. Only do this for the first person in a household (see §5).

The sign-in is stored "this device only" and bound to the phone's App Attest key, so it never moves
with an iCloud backup or Quick Start. Each phone signs in once. After you enrol a new face in Face ID, the app asks you to
sign in with Apple again. That's expected.

## 4. Retire the old phone (when you replace yours)

1. Tailscale admin → **Machines** → the old iPhone → **…** → **Remove**. Without Tailscale it can't
   reach the server at all, so this is the step that matters.
2. Once the web console is set up ([console.md](console.md), it needs the Apple web Services ID),
   Console → **Devices** → **Sign out this phone** for the old one.
3. Before you give the phone away or sell it: Settings → General → Transfer or Reset iPhone →
   Erase All Content and Settings.

## 5. Adding a household member

### 5.1 Tailscale access
The free Personal plan allows up to 6 users. In the Tailscale admin → **Users** → **Invite users** →
their email. They accept from the email with their own login, then do §1 on their phone.
Before inviting anyone, restrict the policy so members can reach only the DollarGuru server over
HTTPS ([mac-server-setup.md](mac-server-setup.md) §3.2, the `grants` line). Otherwise they can also
reach your other devices.

### 5.2 TestFlight access
Internal testers must be users on your App Store Connect team (up to 100):
1. App Store Connect → **Users and Access** → **+** → their first and last name and the email of their
   Apple ID → role: the least access is enough (try **Customer Support**; if they don't show up as
   an eligible tester in step 3, change it to **Marketing**) → Apps: DollarGuru → Invite.
2. They accept the email invitation ("Join the team") with that Apple ID.
3. App Store Connect → DollarGuru → **TestFlight** → **Household** group → **Testers +** → tick them → Add.
4. They get a TestFlight email and do §2 on their phone.

### 5.3 Signing in: wait for household sharing
**Joining an existing household isn't built yet.** You can already choose who
sees each account ([household.md](household.md)); invites come with the next parts of milestone M1.12. Until then, anyone who signs in
with a new Apple ID gets **Set up your household**, and Create would make a second, separate,
empty household. So for now:
- A second adult can install Tailscale and the app, but should **not** tap Create. Close the app
  until M1.12 ships, then sign in again and accept your invite.
- If someone already created a household by mistake, nothing is lost. M1.12 will need a way to
  merge or leave it. Note it, and mention it when that milestone is specced.

## 6. Checklist for each phone

- [ ] Tailscale installed, logged in, toggle on, `/readyz` shows `ready` in Safari
- [ ] TestFlight shows DollarGuru with the latest build
- [ ] Signed in with Apple, Face ID allowed, Home shows the household
- [ ] Old phone removed from Tailscale Machines (replacement only)
