# Plaid: connect banks, watch the Item budget, repair

Plaid connects your banks so transactions and balances arrive by themselves (M1.3). It only
**reads**: DollarGuru never asks Plaid for money movement, account and routing numbers, or
payments (INV-10). Only the **worker** holds Plaid's secret; the API and the app never see it.

## 1. One-time setup (about 15 minutes)

1. Sign in at <https://dashboard.plaid.com>. Your team is on the free **Trial** plan: up to
   **10 Production Items, ever** (an Item is one bank login). Removing an Item does **not**
   give its slot back, so link carefully (§3).
2. **Team settings › Keys**: copy the `client_id` and the **Production** secret. (The Sandbox
   secret is only for the optional smoke test in §6.)
3. **Developers › API › Allowed redirect URIs**: nothing to add. Canadian banks don't use OAuth,
   so Link needs no redirect URI. (US banks will, in Phase 5.)
4. On the Mac, in Terminal from the repo folder:
   ```bash
   make secrets-set NAME=plaid_client_id     # paste the client_id at the hidden prompt
   make secrets-set NAME=plaid_secret        # paste the Production secret
   make prod-stop && make prod-up            # the worker reads its keys when it starts
   ```
5. Check: the console's **Ops › Sync › Plaid** shows `production` with "Worker with keys: since
   …". The app's Connect a bank is now enabled (iOS, PR B).

The server stays on Plaid **Production** (`DG_PLAID_ENV` defaults to `production` in prod and to
`sandbox` in dev and test; crossing them is refused at startup).

## 2. Connecting a bank (in the app)

Money › Connect a bank (or Settings › Connections). The app shows "Uses 1 of your 10 free bank
connections (N left)", then opens Plaid's own screens. After you sign in to the bank, the
connection appears within seconds and history (up to 2 years) fills in over the next minutes to
an hour: the worker syncs again at 5 min, 30 min and 2 h.

- **Tangerine** is its own Item (separate login from Scotiabank).
- **Sun Life**: search for it in Link. If your plan doesn't appear, use statement imports (M1.6).
- Each connected bank is filed under the person who linked it. If Alex and Sam share a joint
  account and both link the bank, the second route stays in reserve (not shown twice) and takes
  over if the first stops syncing for 3 days.

## 3. The Item budget

| Used | What happens |
|---|---|
| 0–7 | "Uses 1 of your 10 free bank connections" |
| 8–9 | Stronger warning before Link opens |
| 10 | "Plaid may refuse new connections". Plaid refuses with `TRIAL_CONNECTION_LIMIT`; the link ends `item_limit` and the app offers statement import |

- Linking the **same bank again for the same person** is refused before any Item is created: use
  **Repair** on the existing connection instead (it uses no slot).
- `cli plaid status` shows the count. Run it from the repo on the server Mac with the owner URL
  (same pattern as the console runbook):
  ```bash
  export DG_DATABASE_URL_OWNER=postgresql://dg_owner:<password>@127.0.0.1:5432/dollarguru
  uv run python -m dollarguru.entrypoints.cli plaid status
  ```
  If it ever disagrees with the Dashboard (**Usage**), correct it with `plaid set-count`; after
  upgrading to a paid plan raise the cap with `plaid set-cap --env production --cap 100`.

### Investments

Holdings, investment activity and liabilities are separate calls. If one fails, the others still
run. Each is made at most once a day, and again on **Sync now**. `INTERNAL_SERVER_ERROR` for days
is a fault at Plaid: open a support ticket with the `request_id` from the sync's error detail. Console › Ops › Sync lists how each call
answered (`OK` or Plaid's code).

- Contributions, withdrawals and grants become transactions and link to the bank side.
- "We don't recognise this account type": confirm or change it on the account's page in the
  app or the console. Set a missing registered plan (TFSA, RESP, …) there too.

After deploying M1.4, once, on the server Mac:

```sh
HH=$(docker exec -u postgres dollarguru-prod-postgres-1 \
  psql -d dollarguru -Atqc "SELECT id FROM household ORDER BY created_at LIMIT 1")
dgcli() { docker exec dollarguru-prod-worker-1 python -m dollarguru.entrypoints.cli "$@"; }
# 1. Press Sync now on each bank in the app, and wait a few minutes.
dgcli reproject --household "$HH"            # 2. activity stored before this version; no Plaid calls
dgcli plaid investments --household "$HH"    # 3. result codes and counts
```

The report holds bank names, codes, types and counts, never account names, amounts or numbers, so
it is safe to share.

## 4. Repair ("needs attention")

| What the app says | Why | Do |
|---|---|---|
| Sign in to your bank again | password changed, or the bank asks again (`ITEM_LOGIN_REQUIRED`) | **Repair**: Plaid's screens in update mode; same connection, history kept, no new Item |
| Access was withdrawn | you or the bank revoked Plaid's access | **Import a statement**, or connect the bank again (uses a new Item) |
| The bank isn't responding | the bank or Plaid is down | nothing; it retries with backoff. Post a notice on **Ops › Notices** if it lasts |
| Connected, but no accounts yet | Plaid is still collecting history (`transactions: NOT_READY` in `sync_run.error_detail`) | wait for the follow-up syncs (+5 min, +30 min, +2 h). Don't disconnect: a new link uses another Item |
| Sync now did nothing new | Plaid refreshes at most a few times a day per Item | wait for the follow-up syncs (+2, +10 min) |

**What to do when RBC (or any bank) breaks for days:** the connection detail lists **Import a
statement** first; import the month's CSV or PDF (`imports.md`). When Plaid recovers, its rows
meet the imported ones in duplicate review instead of doubling up.

**When connecting a bank fails**, open the console's **Ops › Sync › Latest attempts**. Each attempt
from the last 7 days shows the steps inside Plaid's screens, Plaid's error code and Plaid's
session id. Search the session id in Plaid's
[Item Debugger](https://dashboard.plaid.com/activity/debugger) (choose **Plaid ID**), or give it to
Plaid support. Several `SUBMIT_MFA` or `TRANSITION_VIEW` steps in one attempt mean Plaid kept asking
the bank, not DollarGuru. An `OPEN_OAUTH` step means the bank now uses OAuth and Link needs a
redirect URI (§1 step 3).

## 5. Disconnect

Settings › Connections › Disconnect: accounts keep their history; the worker asks Plaid to remove
the Item, then deletes our copy of the access token. The slot is **not** returned. A failed
removal is retried; failures show on **Ops › Jobs** (`connectivity:forget_credential`).

## 6. Optional: Sandbox smoke test (on a dev machine, not the server)

With the **Sandbox** secret in a dev vault and `DG_ENV=dev`:

```bash
uv run python -m dollarguru.entrypoints.cli plaid smoke    # Tartan-Dominion Bank of Canada (ins_43)
```

It links Plaid's Canadian test bank, runs the adapter, prints the raw-record counts and removes
the Item. Nothing is written to the database. `plaid institutions "lakeshore"` searches Plaid's
Canadian institutions with the configured keys.

## 7. Adding a bank's Plaid id to reference data

Link reports a Plaid institution id (`ins_…`). After linking, add it to the bank's entry in
`backend/src/dollarguru/refdata/institutions.yaml` inside its `meta` mapping as
`provider_ids: {plaid: ins_…}` (for example `meta: {provider_ids: {plaid: ins_123}}`), then
`make refdata`. Until then the bank is matched by name.
