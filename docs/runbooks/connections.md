# Bank connections: status, repair and re-projection

What each connection status means, what fixes it, and how to rebuild a connection's transactions
after a parser fix. The design is in `docs/specs/M1.1.md`. The app's Health Center and the
console's **Connections** page show the same data.

## 1. How syncing works

- Each connection syncs about every 6 hours (with up to 30 minutes of jitter), when the app opens
  and the last sync is over an hour old, and when someone taps **Sync now** or pulls to refresh.
  A manual refresh inside the adapter's minimum interval (15 minutes by default) is refused with
  "try again in N minutes".
- The worker fetches pages from the provider. Each page is stored encrypted, projected into
  transactions and balances, and committed with its cursor, so an interrupted sync resumes where it
  stopped. Fetching the same data twice stores nothing new.
- Only the worker can decrypt raw records and provider tokens. The API never holds the key.

## 2. What each status means

| Status | Means | What fixes it |
|---|---|---|
| `healthy` | The last sync succeeded | Nothing |
| `degraded` | The last sync failed with a temporary error (bank down, rate limit, provider error) less than 72 h after the last success. Retries back off: 5, 20, then 80 minutes, then the normal schedule | Usually nothing: it heals by itself. A notice (§5) tells the household why |
| `needs_reauth` | The bank wants the person to sign in again (password changed, MFA) | The person taps **Fix** in the app (re-link, Plaid in M1.3). Retrying can't help, so the scheduler waits |
| `broken` | Temporary errors for 72 h or more since the last success | Check the institution (notice?), then **Sync now**. If the bank can't be reached for long, "Import a statement instead" (M1.2) |
| `disabled` | The person disconnected it, or consent was withdrawn at the bank | Connect it again. History stays; the provider token is deleted |

Accounts show `synced`, `syncing`, `needs_attention`, `disconnected` or `manual`. The **balance at
risk** in the Health Center is the total size (absolute value, in the household currency) of linked
accounts whose connection is not healthy or whose balance is stale.

## 3. Review items in the Health Center

- **Possible duplicates.** When a new transaction looks like one already stored (same account,
  amount and close dates), the newer one is held out of totals. **Confirm** keeps it out (it was a
  duplicate); **Dismiss** counts it (they were two real charges).
- **Link suggestions.** When a provider reports an account that only loosely matches one you
  already have, a new account is created and the match is suggested. **Accept** moves the new
  account's history onto the existing account and hides the new one; **Dismiss** keeps both.
- **Data-quality findings.** `inverted_sign` (charges arrive as credits), `currency_mismatch`,
  `stale_liability` and `missing_balance`. **Fix** on an inverted sign flips the account's sign and
  re-projects its transactions; the others are dismissed once checked.

Every action is written to the household audit log.

## 4. Re-projection after a parser fix

The ledger is a projection of the raw records. When an adapter's mapping changes (its `version`
goes up), rebuild the affected connections. Transaction ids stay the same, so categories, splits,
notes and transfer links survive.

```sh
# On the host, with the app role's URL (make dev-env prints the dev one):
export DG_DATABASE_URL=postgresql://dg_app:...@127.0.0.1:5432/dollarguru
uv run python -m dollarguru.entrypoints.cli reproject --household <household-uuid>
uv run python -m dollarguru.entrypoints.cli reproject --household <household-uuid> --adapter plaid
uv run python -m dollarguru.entrypoints.cli reproject --household <household-uuid> --connection <uuid>
```

On the server Mac the database password is in the vault, so run it inside the worker instead:
`docker exec dollarguru-prod-worker-1 python -m dollarguru.entrypoints.cli reproject …`
([categorization.md](categorization.md) §2 has the full commands).

Each connection gets one queued job; asking again while it waits does nothing. The worker runs it
under the same per-connection lock as syncs, so the two never overlap. Watch it on the console's
**Ops > Jobs** page (`connectivity:reproject`).

## 5. Institution notices

When a bank has a known outage, post a notice so the household sees why its connection is
degraded instead of guessing. Console: **Ops > Notices** (operators, after the passkey check):
choose the institution, severity, a short title and the text, then **Post**. **End** it when the
bank is back. Both are written to the system audit chain (`ops.notice_posted`,
`ops.notice_ended`).

## 6. Ops > Sync panel

Counts only, never household data: connectivity jobs by task and status (with a link to the failed
syncs on **Ops > Jobs**), the last scheduler run, and the `/v1/sync` compaction horizon. Change-log rows older
than 30 days are compacted daily at 03:30; an app whose cursor is older than that gets a full
resync (HTTP 410), which it handles by itself.

## 7. In development

`make dev` loads Rivera with `--linked-via-adapter` and runs `cli dev-sync`, so the Plaid and
Flinks connections fill their accounts through the fixture adapter and the real pipeline. Export
the lines `make dev-env` prints (they include `DG_ADAPTER_OVERRIDES=plaid:fixture,flinks:fixture`)
before starting the worker, so scheduled syncs also use the fixture. A dev database loaded before
M1.1 has the old directly-inserted rows: recreate it (`docker compose -f infra/compose.yaml --profile dev down -v`,
then `make dev`) or the first sync will show possible duplicates.
