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

Inviting isn't built yet. Prepare it now in the console, **Who sees what**:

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

## 3. Good to know

- **Budgets count only Shared accounts**, in past months too. Making an account Private can lower a
  budget's "spent".
- **New accounts** start Private once two people can sign in, Shared before that.
- **An account without an owner who signs in**, such as a child's, is always Shared.
- **You can't remove another owner who signs in.** They do it themselves, and only while the
  account is Shared.
- **Private means private in the app.** Whoever runs the server can technically reach the database
  and its backups.

## 4. Something looks wrong

| You see | Why |
|---|---|
| "The other side is in an account you can't see" | The transfer is linked to someone's private account. Only a person who sees both sides can change the link |
| "Something you can't see" on the audit page | Someone changed something in their private account. Who and when are shown, not what |
| A rule marked "Only for you" | It was learned from corrections in an account others can't see. It stops working once that account is Shared |
| Undo is refused | The action also changed rows you can't see. The person who can see them can undo it |
| You can't save a level | Only an owner of the account can, and a viewer of the household can't change owners |
| The phone reloads everything | Someone's level or owners changed, so each phone drops its copy and loads again |
