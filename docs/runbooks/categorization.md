# Categories and transfers

How transactions get their categories (M1.8), and how to run it again.

## 1. What decides a category

The first match wins:

| Step | Source | Notes |
|---|---|---|
| `person` | You | Final. Nothing automatic changes it |
| `transfer` | Two of your accounts with opposite amounts, up to 5 days apart | The outgoing side says what it was: card payment, TFSA contribution, transfer |
| `rule` | Your rules, in your order | |
| `wording` | The bank's own words: interest, service charge, payroll, "transfer to" | |
| `merchant` | The merchant's usual category (`refdata/merchants.yaml`) | |
| `provider` | Plaid's category, only when Plaid is highly confident | An estimate |
| `claude` | Claude's suggestion, only if you switched it on (section 6) | Waits in Review |
| `none` | Nothing matched | `Uncategorized`, in Review |

It runs by itself after every sync, import and manual entry (job `ledger:classify` on the console's
**Ops > Jobs** page). An e-Transfer to someone outside the household can be anything, so it goes to
Review unless a rule covers it.

## 2. First time, after deploying this version

Your existing Plaid history was stored before DollarGuru kept Plaid's merchant names and
categories. Read them from the stored records once. This makes no Plaid calls and uses no
connection slot.

On the server Mac, in Terminal:

```sh
HH=$(docker exec -u postgres dollarguru-prod-postgres-1 \
  psql -d dollarguru -Atqc "SELECT id FROM household ORDER BY created_at LIMIT 1")
dgcli() { docker exec dollarguru-prod-worker-1 python -m dollarguru.entrypoints.cli "$@"; }

dgcli reproject --household "$HH"
```

The command prints "queued" once and returns; the worker does the job in the background, and
nothing more appears in Terminal. Wait until `connectivity:reproject` shows `succeeded` on
**Ops > Jobs** (a minute or so), then:

```sh
dgcli ledger classify --household "$HH" --all
```

When `ledger:classify` is done, print the counts:

```sh
dgcli ledger coverage --household "$HH"
```

The output holds only counts and Plaid's category codes: no descriptions, amounts or names, so it
is safe to paste into the project chat.

## 3. Reading the counts

- `waiting`: not looked at yet. It should be gone once the job is done.
- `none`: nothing matched. This is what Review, your rules and (if you switch it on) Claude are for.
- `no category, by reason`: `no_match` is a shop nothing recognizes. `wording:…` is something only
  you can know, such as an e-Transfer or a cheque; a rule helps, Claude is never asked.
- `Claude could be asked about`: how many shops, and transactions, switching Claude on could cover.
- `transfers unsure`: several rows could be the other side. They wait for you in Review.
- `provider categories we don't map`: Plaid codes we have no category for. Some are left out on
  purpose, because the code says too little ("other", a deposit).

## 4. Run it again

Needed only when something other than a transaction changed: `refdata/merchants.yaml`,
`refdata/descriptor_patterns.yaml`, or an account's type.

```sh
dgcli ledger classify --household "$HH"        # the last 90 days
dgcli ledger classify --household "$HH" --all  # everything
```

Running it twice does no harm: it writes only what changed, as a new version, and never touches
what a person decided.

## 5. When something looks wrong

| You see | Why | Do |
|---|---|---|
| The job fails with `categories missing` | The reference data is older than the code | `make prod-deploy` loads it; in dev, `make refdata` |
| A transfer isn't linked | The other account isn't connected, the amounts differ (a fee), or more than 5 days passed | It still counts as a transfer if the bank's wording says so |
| A rule does nothing | Its category is gone, or its conditions can't be read. The job's log line counts these as `unusable_rules` | Fix or disable the rule |

## 6. Sorting, rules and undo in the console

- **Review** groups what needs you by merchant. Pick a category for a group; tick "always" to make
  a rule of it.
- **Rules** run in the order shown. **Preview** says how many past transactions a rule matches and
  would change. Past rows change only if you tick that box.
- **Activity** lists every change with **Undo**. A row you changed again since
  keeps the newer change.

## 7. Switching Claude suggestions on or off

Off by default. Look at `ledger coverage` first: if few shops have the reason `no_match`, it isn't
worth it. What is sent, and what never is: `docs/06-security-and-privacy.md` §1c.

1. The worker needs the Anthropic key, the same one that reads statements ([imports.md](imports.md)).
2. Each person signs in to the console, opens **Household > Grant a consent**, chooses their own name
   and "Claude may suggest categories". The app has the same switch under **Settings > Claude
   suggestions**. You can't do this for someone else.
3. `ledger:suggest_categories` runs by itself. The suggestions appear in **Review**.

To stop, revoke the consent in the same place: suggestions you haven't confirmed go away. To keep one
account out, switch it off in the app under **Settings > Claude suggestions**. The monthly
limit is US$1 (`DG_LLM_CATEGORIES_MONTHLY_CAP_USD` on the worker), inside the US$5 limit for all
Claude use. **Ops > Sync** shows what was spent.
