# Household: who sees what

How account privacy works (M1.12), and what to do before a second person joins. The rules in full
are in `docs/specs/M1.12.md` §3.

## 1. After deploying this version

Migration `0016_sharing` runs with the deploy. It prints
`0016_sharing: N private accounts had no owner who can sign in; now shared`. If N is not 0, open
**Who sees what** in the console and check those accounts.

With one person signing in, nothing looks different: you own your accounts, so you see all of them.

**Going back to an older version** works only while one person signs in to each household. The older
version doesn't hide private accounts, so the downgrade refuses otherwise.

## 2. Before you invite anyone

Prepare it in the console, **Who sees what**:

1. **Owners.** A connected or imported account belongs 100% to the person who added it. Press
   **Change** on each joint account and enter both owners, such as 50 and 50.
2. **Level.** Choose what the others see:

| Level | Others see |
|---|---|
| Shared | Everything |
| Balance only | Name, type, bank and balance over time. No transactions. They can still see the balance move from day to day |
| Private | Nothing, not even that it exists |

An owner always sees the whole account. Nobody else can open it, not even a household owner. With
two owners, the stricter choice applies.

## 3. Inviting someone

**Keep it off until the iPhone app can do it too** (M1.12 PR 3). Without that version, the phone of
a second person offers only "Set up your household". To switch it on, set `DG_INVITES=on` in
`infra/hosts/mac.local.env` and deploy.

1. They need Tailscale first, and for the phone TestFlight ([iphone-setup.md](iphone-setup.md)).
2. Console → **Members**. The page asks you to confirm it's you if your sign-in is older than
   5 minutes. Check **What they will see**, then choose a person and a role, and press **Make a code**.
3. The code is shown once. Send it in a message. It works for one person and expires after 7 days.
4. They sign in with Apple, choose **Join a household** and enter it. They see nothing yet.
5. Your **Members** page now shows "asks to join" and a 6-digit number. Ask them, by phone or in
   person, which number they see. Only if it is the same, press **The number matches, let them in**.

Invite a person who is already listed under Household by choosing their name, so that accounts
recorded as theirs stay theirs.

| Role | May |
|---|---|
| Owner | Everything an adult may, and invite, remove and change roles |
| Adult | Add accounts, edit transactions, rules and budgets |
| Viewer | Look |

No role opens someone else's private account.

## 4. When someone leaves

On **Members**, anyone can leave and an owner can remove someone. At once:

- They can't open the household any more, and their consents end.
- Their bank logins are disconnected and the stored access is deleted.
- Shared accounts stay as history. Joint accounts stay with the other owner, at the level they had.
- Their own Private and Balance only accounts are **sealed**: nobody sees them.

If they come back, send a new code. With the **same Apple sign-in** they get their place and their
sealed accounts back, and connect their banks again. Another Apple sign-in can't take their place.

The last owner can't leave: make someone else owner first. A household made by mistake can be
deleted on the same page while it has no accounts, connections, files or other members.

**Going back to an older version** is refused while there are sealed accounts, because the older
version would show them.

## 5. Good to know

- **Budgets count only Shared accounts**, in past months too. Making an account Private can lower a
  budget's "spent".
- **New accounts** start Private once two people can sign in, Shared before that.
- **An account without an owner who signs in**, such as a child's, is always Shared.
- **You can't remove another owner who signs in.** They do it themselves, and only while the
  account is Shared.
- **Private means private in the app.** Whoever runs the server can technically reach the database
  and its backups.

## 6. Something looks wrong

| You see | Why |
|---|---|
| "The other side is in an account you can't see" | The transfer is linked to someone's private account. Only a person who sees both sides can change the link |
| "Something you can't see" on the audit page | Someone changed something in their private account. Who and when are shown, not what |
| A rule marked "Only for you" | It was learned from corrections in an account others can't see. It stops working once that account is Shared |
| Undo is refused | The action also changed rows you can't see. The person who can see them can undo it |
| You can't save a level | Only an owner of the account can, and a viewer of the household can't change owners |
| The phone reloads everything | Someone's level or owners changed, so each phone drops its copy and loads again |
| "Inviting is not switched on" | `DG_INVITES` is off, see §3 |
| "This code is not valid" | Mistyped, used, cancelled or expired. The answer is the same on purpose. Make a new one |
| "This place belongs to another Apple sign-in" | The listed person once signed in with another Apple ID. Use that one, or invite them as someone new |
| "The numbers differ" | The page was out of date, or someone else used the code. Turn them away and make a new code |
| Nothing under "Who changed what" about a bank someone connected | Only that person sees it, as the accounts behind it can be private |
