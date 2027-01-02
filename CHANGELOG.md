# Changelog

All notable changes, one entry per milestone. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added — M1.12 Household sharing, PR 2: people, backend and console (`docs/specs/M1.12.md` §14)
- **Invite someone** with a 16-character code that works for one person and expires after 7 days. They enter it, you both see the same 6-digit number, and they get in only when you confirm it. The server keeps only a hash of the code.
- **Inviting is switched off** until `DG_INVITES=on`. Leave it off until the iPhone part (PR 3) is installed.
- **Roles** Owner, Adult and Viewer can be changed. A household always keeps an owner.
- **Leaving and removing** end access at once, withdraw that person's consents and disconnect their bank logins. Shared and joint accounts stay. Their other accounts are sealed: nobody sees them until the same Apple sign-in comes back.
- **Who changed what**: one page for changes to accounts, transactions, rules, budgets, connections, imports, people and roles, without entries about accounts you can't see.
- **Delete a household** made by mistake, if it has no accounts, connections, files or other members.
- Console pages **Members**, **Join a household** and **Who changed what**, and a button to switch between households. Changing members needs a sign-in or passkey check in the last 5 minutes.
- API 0.11.0, additions only: `/v1/members`, `/v1/invitations`, `/v1/join`, `/v1/activity`, `DELETE /v1/household`. New permission `members.manage` for owners.
- Migration `0017_people` (table `household_invitation`, `person.left_at`). It can't be undone while there are sealed accounts.

### Added — M1.12 Household sharing, PR 1: privacy, backend and console (`docs/specs/M1.12.md` §13)
- **Three levels per account**: Shared, Balance only (others see the balance, not the transactions) and Private (others see nothing). Only an account's own owners can change its level or open it, whatever anyone's role. With several owners the strictest choice applies. Until now the level was stored but not enforced.
- **Enforced by the database**: a second row-level security policy hides the rows, and hides them too when no person is named. Background jobs ask for everything explicitly, and a test keeps that out of the API.
- **Nothing tells on a private account**: transfers say the other side is in an account you can't see, corrections there make rules only for you, `/v1/sync` leaves hidden changes out, and matching, undo, imports, connections and the audit page follow the same rule.
- **Household budgets count only Shared accounts**, so everyone sees the same number.
- **Owners and shares can be edited**, for joint accounts.
- New accounts start Private once two people can sign in to the household, unless you choose. In a one-person household they start Shared, as before.
- Console page **Who sees what**. Runbook `docs/runbooks/household.md`.
- API 0.10.0, additions only: `GET /v1/account-sharing`, `PUT /v1/accounts/{id}/sharing` and `/owners`. Taking a transaction out of a budget now answers 404 when there is no such transaction. New permission `sharing.edit` for owners and adults.
- Migration `0016_sharing`. A private account that nobody could open becomes Shared, and the upgrade prints how many. It can't be undone while two people sign in to a household, because the version before it hides nothing.

### Fixed — Contributions to Tangerine funds (`docs/specs/M1.4.md` §16)
- A contribution that Plaid sends as a "transfer" of cash now enters the ledger and links to the bank side, and a deposit reversal counts as money out. The wording decides, because Tangerine's amounts have the opposite sign from Plaid's documentation. Run `reproject` once after deploying to bring in the stored ones.
- Investments and loan details are asked for even when Plaid left them off the connection while linking (Scotiabank, spec §17). A failing one is tried once a day and on **Sync now**, and shows in `plaid investments`.
- Tangerine's Plaid id is in the reference data (`make refdata`).
- `plaid investments` names every bank, also one missing from our reference data.

### Added — M1.9 Budgets, PR 1: backend and console (`docs/specs/M1.9.md` §12)
- **Budgets** with a total, optional lines and "Everything else": monthly, quarterly, yearly, every two weeks, twice a month, or one event. Narrow one to accounts, tags or merchants. One purchase can count in several budgets without changing your spending.
- **Always current**: nothing about a period is stored, so a late transaction, a new category or an undo is right at once, in past periods too.
- **Rollover** per line (unused, overspent or both, with a limit), a **projection** from what you usually spend in the rest of the period, and a status: on track, near the limit, heading over, over.
- **Plan changes** apply to this period, from now on, or from the next one. Past periods keep the plan they had.
- **By hand**: add a transaction to a budget, take it out, or count it in another period. The choice follows a pending transaction when it posts.
- Amounts in another currency use the Bank of Canada rate; one without a rate is reported, never left out silently.
- Console page **Budgets**, and "Counts in" on every transaction. Runbook `docs/runbooks/budgets.md`.
- API 0.9.0, additions only. Migration `0015_budgets` (five tables), reversible. New permission `budgets.edit` for owners and adults.

### Added — M1.4 Bank investment accounts, part 2: iOS (`docs/specs/M1.4.md` §15)
- **Type and registered plan** on every account's page, and a "We don't recognise this account type" card to confirm or change a guess.
- **Importing an investment statement** shows what each row is and whether it stays inside the account, "Paid from outside this account" on purchases, the plan, holdings and GIC terms, and a switch to keep them or not.
- Uses API 0.8.0. Deploy the server before the app build.

### Added — M1.4 Bank investment accounts, part 1: backend and console (`docs/specs/M1.4.md`)
- **Contributions, withdrawals and grants** from Plaid's investment activity become transactions and link to the bank side. The direction comes from the activity type, because Plaid signs a contribution that buys a fund like a purchase. Purchases, sales, dividends and fees stay inside the account.
- **Holdings and activity are separate Plaid calls**: one failing no longer hides the other. Each is made at most once a day, and again on Sync now.
- **Investment statements and GIC confirmations**: Claude, with your consent per file, also reads the plan, each row's activity, holdings and GIC terms. New checks: holdings add up, units times price, GIC dates. Holdings and terms can be kept for Phase 2; they never change a balance.
- **Registered plan can be edited**; linked contributions are then filed again, except those you edited.
- **"We don't recognise this account type"** finding, to confirm or change. Plaid GIC accounts become "GICs and bonds".
- CLI `plaid investments --household` (codes and counts only) and the same call results on Ops › Sync.
- API 0.8.0, additions only. Migration `0014_investments`, reversible.

### Fixed
- **Claude could read only one unknown statement per household**: agreeing to a second file failed with a server error, and so did listing consents after the first.
- A dismissed data-quality finding no longer comes back at the next sync.
- An investment statement no longer fails its check because market value moved.
- A contribution to an account without a plan keeps the plan the bank's wording names.

### Added — M1.8 Transfers and categorization, PR 3: iOS (`docs/specs/M1.8.md` §16)
- **Money › Transactions**: search every transaction, filter by Review, Income or Transfers, and open one to see its category, "Why this category?", splits, note, tags, the other side of its transfer and its history. Saved lists open offline; changes need a connection.
- **Change a category**, then apply it to similar transactions or always do it. Split, exclude, link or unlink a transfer, edit the note and tags.
- **Review**: one card per shop, biggest total first. Swipe right to accept, left to change; the same choices are always there as buttons.
- **Add a transaction** by hand, with shop autocomplete, category, split and note.
- **Settings**: Rules (proposals, order, preview), Categories, Activity with Undo, and Claude suggestions with exactly what is sent, your own consent and a switch per account.
- API 0.7.1: `GET /v1/ai-exclusions`. No response changed and no migration. Deploy the server before the app build.

### Fixed — Account names for imported statements (`docs/specs/M1.2.md` §13)
- Accounts created from a statement no longer all read "Imported account". A new one is named after its bank and type ("RBC Royal Bank chequing"), with the last four digits when the file has them, and a number when that name is taken. Accounts that already exist keep their name until you rename them.
- iOS: **Rename** on every account's page (an empty name goes back to the original), and a name field in the import preview when a statement goes into a new account.
- API 0.6.1: `POST /v1/imports/{id}/commit` takes optional `names`. No response changed and no migration. Deploy the server before the app build.

### Added — M1.8 Transfers and categorization, PR 2: edits, review, rules and console (`docs/specs/M1.8.md` §15)
- **Search every transaction** by words, account, category, merchant, tag, amount, date, direction and state, and open one to see its category, "why this category?", the other side of its transfer and every past version.
- **Edit**: category, splits that must add up, note, tags, exclude, business; one category for many rows at once. A change made by someone else in the meantime is never overwritten (`409`). **Activity** lists every change, and each can be undone.
- **Review**: rows that need you, grouped by merchant, with suggested transfers to confirm or reject. "Always" makes a rule from the decision.
- **Rules**: create, preview against past transactions, reorder, switch on and off. A rule changes past rows only when you ask for it. After two separate corrections of the same merchant, a rule is proposed; nothing applies until you accept it.
- **Your own categories**, under the existing groups. Transfers can be linked, confirmed and unlinked by hand.
- **Claude suggestions, off by default.** For shops nothing else recognizes, Claude Haiku may be asked for a category once each person agrees for themselves. Only the cleaned shop name, in or out, the kind of account and the category list are sent. Never amounts, dates, people's names, e-Transfers, cheques or pay. Answers wait in Review. At most US$1 a month (`DG_LLM_CATEGORIES_MONTHLY_CAP_USD`), inside the existing US$5 cap. An account can be kept out.
- Console pages **Transactions**, **Review**, **Rules**, **Categories** and **Activity**; Ops > Sync shows Claude's cost by purpose.
- `ledger coverage` breaks down the rows without a category by reason, and counts the shops Claude could be asked about.
- API 0.7.0, additions only. Migration `0013_ledger_edits` (`rule.applies_since`; `dg_ops` may read `llm_usage.purpose`), reversible.

### Added — M1.8 Transfers and categorization, PR 1: backend pipeline (`docs/specs/M1.8.md`)
- **Every transaction gets a category, or goes to Review.** A worker job (`ledger:classify`) runs after every change to transactions and tries, in order: a linked transfer, your rules, the bank's own wording, a known merchant's default, Plaid's category when Plaid is confident. Each result keeps its step and reason. A person's edit is never overwritten, and running it again changes nothing.
- **Transfers between your own accounts** are linked when the amounts are opposite, at most 5 days apart and at least one side looks like a transfer. When several partners fit, they are only suggested. A link breaks by itself when a side is removed or changes amount.
- **Merchant names**: the same shop gets the same key from Plaid, a CSV or a PDF. Plaid's merchant, category and the bank's original wording are now kept with each transaction (adapter `plaid/2`: run `reproject` once for existing history).
- CLI `ledger classify --household [--all]` and `ledger coverage --household` (counts only). Runbook `docs/runbooks/categorization.md`.
- Migration `0012_categorization`: `txn_enrichment`, `ledger_edit`, `category_suggestion`; step and reason on `txn_annotation`; status on `transfer_link`. No API change.

### Changed
- Undoing an import is refused only when a person edited or linked its transactions; automatic categories don't count.
- When the bank changes an amount, splits are adjusted in the same transaction (a split over several categories goes to Review). The monthly drill checks each transaction's current version.
- A person's edits on a pending transaction, or on a manual entry that is then corrected, move to the row that replaces it.
- Replaying older raw records (`reproject`) no longer brings an older amount or description back for a moment.
- Transactions the bank removes, and decisions on possible duplicates, now raise `ledger.transactions_changed`.
- `cli reproject` also works inside the worker container, where the database password comes from the vault.

### Added — Plaid connection diagnostics (`docs/specs/M1.3.md` §15)
- A failed bank connection now records Plaid's exact error code, session id and each step inside Plaid's screens as it happens, so an attempt that never finishes still shows where it stopped. Codes only: nothing typed, searched or chosen, and no account data. Kept 7 days, shown on console **Ops › Sync › Latest attempts**.
- API 0.6.0: `POST /v1/link-sessions/{id}/events`; the exit report takes Plaid's ids. Migration `0011_link_diagnostics`. Deploy the server before the app build.

### Added — M1.3 Plaid adapter, PR B: iOS (`docs/specs/M1.3.md` §7)
- **Connect a bank** (Money › ⋯, Settings › Connections › +, and a connection's other routes): a sheet that says what happens (Plaid's own screens, read-only, up to 2 years of history) and how many free connections are left, with a stronger warning from 8 and statement import offered at the cap. Then Plaid Link (LinkKit 6.5.10, pinned; only the app target links it), "Connecting…", and the result: connected, already connected (open that connection), closed, or Plaid's error in plain words with "Import a statement instead".
- **Sign in to your bank again** on a connection that needs it opens Link in update mode: same connection, accounts and history.
- **Connection detail**: other ways to bring the bank in (FR-323) and **Disconnect**, whose confirmation says the free Plaid connection isn't given back.
- The app sends Plaid only what Link returns: the public token, institution id and name, and per account its id, name and last digits.

### Added — M1.3 Plaid adapter, PR A: backend and console (`docs/specs/M1.3.md`)
- **Plaid**, through the official `plaid-python` 49 SDK behind a gateway that calls read-only endpoints only: transactions (`/transactions/sync` with cursor restarts), balances, investments (holdings and activity, two years on the first run) and liabilities, all stored as raw records. Amounts are parsed from Plaid's raw JSON as Decimal; the SDK's float models are never read. Canadian accounts map to our kinds and registered plans (TFSA, RRSP, FHSA, RESP, ...).
- **Linking** through link sessions: `POST /v1/link-sessions` (new bank or Repair in update mode), the app polls for the link token, `POST .../complete` hands Link's public token over sealed to the worker's key (the API can't open it), the worker exchanges it, stores the access token encrypted and runs the first sync, with follow-up syncs at 5 min, 30 min and 2 h while Plaid gathers history. **Only the worker holds Plaid's secret.**
- **Item budget** (Plaid's free Trial: 10 Production Items, ever): counted per successful exchange, shown before Link with a warning from 8; at the cap Plaid refuses (`TRIAL_CONNECTION_LIMIT`) and the session ends `item_limit`. A second link of the same bank for the same person never exchanges (it points to Repair). `GET /v1/providers` says whether linking works and how many Items are used.
- **Sync now** asks Plaid to refresh (`/transactions/refresh`) and queues follow-ups at +2 and +10 minutes (no webhooks: the server has no public address). Transactions Plaid withdraws are voided (`provider_removed`), never deleted.
- **Joint accounts**: when two people link the same account, the second route is stored but not projected, and takes over after 72 hours without a successful sync on the first.
- **Disconnect** removes the Item at Plaid before forgetting the token (retried until Plaid confirms).
- **Alternative routes** for a connection (FR-323), `GET /v1/connections/{id}/alternatives`: statement import first while a connection needs attention. A separate endpoint, so installed apps that decode the connection detail strictly keep working.
- Daily `connectivity:purge_files` (04:10): blobs no document points at and uploads that will never be parsed, older than a day (carried over from M1.2). The stack test now imports a CSV through the real worker container.
- API 0.5.0: link sessions, `/v1/providers`, `listAlternativeRoutes`. No existing response gains a field.
- Migration `0010_plaid`: `link_session`, `provider_quota`, Plaid Item reference and metadata on `connection`, primary/secondary link roles, `liability` raw records, `link`/`followup` sync triggers, `provider_removed` voids, `purge` ops runs.
- Console: Plaid panel on **Ops › Sync** (Items used, worker readiness, link outcomes); Plaid products an Item lacks on **Connections**. CLI `plaid status|set-cap|set-count|institutions|smoke`. Runbook `docs/runbooks/plaid.md`.
- INV-10 rules for the Fern-generated SDK: money-movement packages and client attributes (`transfer`, `auth`, `processor`, ...) are refused; only `connectivity/infrastructure/plaid/` may import `plaid`.

### Fixed
- Plaid: investment and mortgage accounts didn't appear while Plaid's investments or liabilities calls failed. Every sync now also lists all shared accounts with their balances (`/accounts/get`), and waits up to 150 seconds for those slow calls (`docs/specs/M1.3.md` §17).
- Plaid: a failure or timeout reading investments or liabilities stopped the sync, and every retry started at the same failing step, so a newly linked bank could stay without accounts and transactions. Transactions are now read first in every run, and the optional products are noted and retried (`docs/specs/M1.3.md` §16).
- Sync now, Repair and scheduled syncs waited behind follow-up syncs planned for up to two hours later. They now run at once.
- iOS showed and recorded a generic error when Plaid stopped with one of its typed errors. The app now says what went wrong for more of Plaid's codes, and shows the code when it has no wording for it.
- iOS could lock after 60 seconds while you approved a sign-in in your bank's app, which closed Plaid's screens underneath. It now waits up to 10 minutes while Plaid is open.
- iOS Money tab and Home showed "No accounts yet" once an account had a statement-imported balance. The server writes whole-second timestamps (a closing balance at midnight) without fractional seconds, and the app's date decoder required them, so the whole account list failed to decode and the app kept its saved empty list. The API client now reads both forms.
- iOS Home's "Some balances may be out of date" banner said "on 0 connections" when every connection was healthy but a balance was old (such as an imported statement past its cycle). It now says the balance hasn't been updated recently.
- iOS connection detail (Settings › Connections › a connection, including **Statement import**) now lists the accounts the connection feeds, each opening the account and its transactions. Before, an import's account could only be found from the Money tab.
- iOS app crashed at launch when the project was generated by an XcodeGen without its setting presets: the app target now sets `LD_RUNPATH_SEARCH_PATHS` itself, so dyld finds `LinkKit.framework`.
- iOS **Settings › Statement imports** now has an **Import a statement** button. Before, it only listed past imports, and the upload lived in Money › ⋯ alone, so the screen looked like it had no way to add a CSV.
- Console **Ops › Sync** page title (its title block swallowed two sections).

### Added — M1.2 File import, PR A: backend and console (`docs/specs/M1.2.md`)
- Statement import: upload (API, console) → preview → commit, for CSV (RBC, Scotiabank bank and card, Tangerine profiles, or a column mapping you save), OFX/QFX, QIF and PDF (RBC chequing, Tangerine chequing and Tangerine Mastercard templates; RBC credit card provisional). The same file twice adds nothing; an overlapping export adds only new rows; identical rows on one day stay separate. Statement checks (opening + rows = closing, running balances) flag rows before commit. Undo voids what only that import brought in.
- RBC chequing PDF and Scotiabank CSV parsers rebuilt from `tools/import_sniff.py` layouts of real files (no data in the repo). `tools/import_sniff.py` prints a file's layout with digits and letters masked.
- PDFs no template knows can be read by Claude Opus 5.5 with your consent for that file; amounts are checked against the PDF's text, rows are stored as estimates after your review, and spend is capped at US$5 per household per month.
- Security: the API never opens an upload (sealed to the worker's intake key); parsing runs in a resource-limited child process with no network; account numbers are stored only as keyed hashes plus the last 4 digits; OFX DOCTYPE/ENTITY refused.
- Manual accounts of any kind, dated balance snapshots and manual transactions (FR-005), via API and console; manual rows meet imported rows in duplicate review.
- API 0.4.0: `POST /v1/documents`, `GET/PATCH /v1/imports/{id}`, commit, undo, discard, extract-with-claude, `DELETE /v1/documents/{id}`, `POST /v1/accounts`, balances, transactions, correct and void.
- Migration `0009_import`: `document`, `extraction`, `import_batch`, `import_profile`, `llm_usage`, `intake_key`; voidable transactions and balances; file connections skipped by the scheduler; `dg_ops` reads import and Claude totals only.
- Console: **Imports** (with the column mapper and Claude consent), **Accounts** (manual forms), and import/Claude totals on **Ops › Sync**. Runbook `docs/runbooks/imports.md`.
- Imported-only accounts go stale after 35 days instead of 72 hours.

### Added — M1.2 File import, PR B: iOS
- Import a statement from the Money tab, a connection's "Import a statement instead", an account's detail, or "Open in DollarGuru" from Files or Mail: upload, then the preview (accounts and where they go, statement checks, first rows, the date-format question, Claude consent for an unknown PDF), then Import. Settings › Statement imports lists past imports with Undo.
- "Update balance" on manual and statement-imported accounts.

### Changed
- `dedupe/2`: rows from one statement file route are never held as duplicates of each other.

### Added — M1.1 Connectivity framework, PR B: iOS
- **Money** tab: accounts grouped by kind with native-currency balances and status badges (up to date, may be out of date, needs attention, manual); account detail with balance date, history start, transactions (pending labelled) and possible duplicates with **Confirm duplicate** / **Not a duplicate**.
- **Settings > Connections** (Connection Health Center): what needs attention, the balance that may be out of date, healthy connections, and "Why does this happen?"; connection detail with the reason, **Try again** / **Sync now**, institution notices and recent syncs.
- **Home** shows "Some balances may be out of date" when the balance at risk is above zero, and drops the "Connect your first account" card once accounts exist.
- App open, unlock and pull-to-refresh ask the server to sync due connections. Each screen's last answer is kept in the encrypted cache for offline use.

### Fixed
- The iOS contract copy listed nullable object fields (account balance, transaction duplicate, connection repair) as required, which would fail to decode a null.

### Changed
- iOS CI: while the hosted macOS image has no Xcode 27, the job builds and tests with its newest Xcode and skips only the snapshot suite (verified on the reference Mac).

### Added — M1.1 Connectivity framework, PR A: backend and console (`docs/specs/M1.1.md`)
- `SourceAdapter` protocol (paged, resumable `fetch`, pure `project`, `repair`) and the adapter contract suite in `backend/tests/contract/adapters/`. The only adapter is `fixture` (Rivera replay, dev and test only); Plaid is M1.3, file import M1.2.
- Sync pipeline in the worker: raw records sealed per household (ChaCha20-Poly1305 data keys wrapped by `kek_v1`, keyed payload hash), projection into transactions and balances with stable ids, pending→posted, possible duplicates held out of totals for review, account auto-link on exact match or a link suggestion, data-quality findings, status engine with backoff (5/20/80 min) and the 72 h `broken` rule, outbox events. Each page commits with its cursor; re-ingesting the same pages stores nothing new (INV-04).
- Jobs: `connectivity:schedule_syncs` (every 5 min, 6 h ± jitter per connection), `sync_connection`, `reproject`, `forget_credential` (per-connection lock), `platform:compact_sync_log` (daily 03:30, 30-day horizon).
- Migration `0008_connectivity`: `data_key`, `connection_credential`, `txn_duplicate_review`, `data_quality_finding`, `link_suggestion`, `institution_notice`; new roles `dg_cred` (credentials, worker only), `dg_sched` (due connections) and `dg_compact` (sync log compaction). The API process never holds the KEK.
- API 0.3.0: 16 operations under `/v1/accounts` and `/v1/connections` (accounts overview and detail, transactions, Health Center, refresh with a 429 inside the minimum interval, repair, disconnect, duplicate review, link suggestions, findings), new permission `accounts.manage` (owners and adults). Writes take an idempotency key.
- `/v1/sync` with `?schema=2` adds connections, account links, sync runs, transactions, balances, review items and institution notices; the default `schema=1` keeps TestFlight builds 1–2 working. Compacted cursors get 410.
- Console: **Connections** page (Sync now, disconnect, duplicates, link suggestions, findings), **Ops > Sync** panel and **Ops > Notices** (institution notices, audited). Runbook `docs/runbooks/connections.md`.
- CLI `reproject` (after a parser fix) and `dev-sync`. `make dev` now loads Rivera with `--linked-via-adapter` and syncs the Plaid and Flinks connections through the fixture adapter; recreate an older dev database first.

### Changed — Runbooks by situation
- `docs/runbooks/README.md` is the "what to do when" index. New: `routine-update.md` (check a PR on the Mac, redeploy the server, ship a TestFlight build with a build-number bump), `iphone-setup.md` (new iPhone, household member: Tailscale, TestFlight, sign-in), `restart-and-recovery.md` (power cut, FileVault login, sleep, "Offline", Docker reset), `troubleshooting.md` (every failure seen on the first deploy and TestFlight install). `first-deploy.md` is now `mac-server-setup.md`; `ios-release.md`, `host-migration.md` (replacement Mac, old Mac gone) and `backup-and-restore.md` (external drive copy, listing snapshots) rewritten. Every command was checked against the Makefile and scripts.
- `make host-setup` warns when the repo is in Documents, Desktop, Downloads or iCloud (launchd jobs can't read those folders without Full Disk Access), and no longer asks for the GitHub CLI.

### Fixed
- `make stack-test` refuses to run on a machine that hosts the real stack: it uses the `dollarguru-prod` project name and its cleanup ran `down -v`, which would have deleted the production database.
- `restore.sh` (also the last step of `make migrate-host-import`) records the restored deploy before starting the stack, so when the tailnet login fails on a new host (the restored vault holds the old, used auth key) `make secrets-set NAME=ts_authkey` and `make prod-up` finish the job; it now says so.

### Changed — Host-built images
- Hosts build the server images themselves from a clean checkout (`DG_IMAGE_SOURCE=local`, the default; `make prod-deploy` and `make secrets-init` refuse uncommitted or untracked changes). CI's `images` job now builds and scans each image (linux/amd64) and publishes nothing: GitHub build attestations are unavailable for user-owned private repositories, so every main push had failed at the attest step, and Actions minutes are scarce. `DG_IMAGE_SOURCE=registry` keeps the attestation-checked GHCR path for later. The first-deploy runbook no longer needs the GitHub CLI or a registry login.

### Fixed
- iOS: a new user with no household saw "Offline" forever (`/v1/sync` answered 409 `household_required`). The app now shows **Set up your household** (household name, your name; CAD and Ontario defaults) and calls `createHousehold` with a retry-safe idempotency key, then syncs. `/v1/sync` documents its 409 in the OpenAPI contract. Snapshot `create-household` added.
- iOS: after Sign in with Apple the privacy cover (logo and lock) stayed over the app until it was backgrounded; the Apple sheet had made the scene inactive while still signed out.
- `make prod-deploy` and `make prod-up` stop with a clear message when the Tailscale node has never logged in and the vault has no `ts_authkey`, instead of leaving the sidecar restart-looping and the API unreachable.
- `make secrets-init` exited silently on a host with no vault identity yet (`has_identity` let `read_identity`'s exit end the script).

### Changed — Postgres 19
- Postgres 17 → 19 (image `postgres:19`, digest-pinned) in the dev, prod and drill Compose files and the integration tests. The Postgres 18+ image keeps its data in `/var/lib/postgresql/<major>/docker`, so the `pgdata` volume is now mounted at `/var/lib/postgresql`.
- `deploy.sh` and `prod.sh up` refuse to start a Postgres image on a data volume from another major version and change nothing; the upgrade is a backup + restore (`docs/runbooks/backup-and-restore.md`, "Upgrading Postgres to a new major version"). An existing dev database must be recreated (`down -v`, `make dev`).

### Added — M0.8 Web console shell (`docs/specs/M0.8.md`)
- Server-rendered console (Jinja2 + vendored, pinned htmx 2.0.11 with SRI; strict CSP, no inline script or style): sign-in, step-up, home, household settings, people, consents, devices, passkeys and the household audit log (owners), with **Verify the hash chain**.
- Generic form layer (Pydantic model + field metadata, inline errors, one-time idempotency key per form) used by the household forms; it calls the same application services as `/v1`.
- Operator (staff) role, deferred from M0.4: `operator_grant` table written only by the owner role through `cli operator grant|revoke|list`, audited on the system chain; operator pages need an active grant and a passkey assertion in the last 15 minutes (`POST /v1/console/step-up/options`, `/v1/console/step-up/verify`; `auth_session.passkey_at`).
- Operator pages: **Health** (database revision, worker heartbeats, queue, periodic tasks, outbox, Bank of Canada rate freshness, M0.6 backups and drills when installed; refreshes every 30 s), **Jobs** (counts, filters, **Retry** for failed and **Cancel** for waiting or running jobs) and **System audit**. Every operator page view is audited (`ops.view`).
- Database roles `dg_ops` (read only, column-limited, system audit chain only by a restrictive policy, no job arguments or outbox payloads) and `dg_jobctl` (no table rights; only `ops_retry_job` / `ops_cancel_job`, `SECURITY DEFINER` functions that check job state and audit). Migration `0006_console` (reversible, after M0.6's `0005_ops`).
- CSRF token bound to the console cookie on every console write, on top of `SameSite=Strict` and the `Origin` check.
- Operator's manual: `docs/runbooks/console.md`, linked from the README.
- Tests: unit tests for health thresholds, form parsing, CSRF, redirects, template rules and the pinned htmx; integration tests for pages, forms, idempotency, household audit, operator guard and step-up, job Retry/Cancel and the `dg_ops` / `dg_jobctl` privileges.

### Changed — M0.8
- M0.4's bare console pages (`/console`, `/console/passkeys`, `/console/console.js`) are replaced by the M0.8 pages; the JSON sign-in API is unchanged. `Permission.AUDIT_READ` (owners). `DG_DATABASE_URL_OPS` and `DG_DATABASE_URL_JOBCTL` settings; `infra/postgres/roles.sql`, Compose secrets and `make dev-env` gain the two roles. `jinja2` added.
### Added — M0.6 Host & ops (`docs/specs/M0.6.md`)
- Container images from one `Dockerfile`: `app` (API, worker, dispatcher, migrations, vault CLI; non-root uid 10001, read-only root) and `ops` (+ restic 0.20.0, checksum-pinned). CI workflow `images`: both architectures, Grype scan (fixable high/critical fail), SBOM and provenance, push to GHCR on main with a GitHub build attestation that `deploy.sh` verifies.
- Production Compose project `dollarguru-prod` (`infra/compose.prod.yaml`): no published ports, internal `db` and `edge` networks, every app container read-only with all capabilities dropped; a Tailscale sidecar node (`tag:dollarguru`, Serve HTTPS → `api:8000`, Funnel off); uvicorn trusts forwarded headers only from the sidecar.
- Secrets: `SecretStore` port (`core/secrets.py`, `SecretValue` never prints or pickles) with `files` and `dev` adapters; age-encrypted vault (`python -m dollarguru.entrypoints.vault`: init with a one-time recovery kit, set/unset from stdin, check, unlock, rekey, rotate-db-password) unlocked into a RAM-only tmpfs volume, one read-only folder per service per `infra/secrets-manifest.yaml`. The identity lives in the macOS Keychain or a TPM2 systemd credential and only ever travels over stdin. Prod settings build database URLs from the vault and refuse `DG_DATABASE_URL*`.
- Database role `dg_backup` (the only `BYPASSRLS` role, read-only sessions) and migration `0005_ops` (`ops_run`: backup, copy, drill, deploy and catch-up records; RLS; the worker may only record catch-up runs). Reversible.
- Backups: `dg-dump` inside the Postgres container (dump and manifest from one exported snapshot), restic to the internal disk (7 daily / 8 weekly / 12 monthly, weekly prune), offsite `restic copy` to S3 `ca-central-1` when configured. Restore drill in the isolated `dollarguru-drill` project (no egress): vault from the backup, counts and audit heads against the manifest, audit chains, RLS catalogue, INV-01, reference data, two-household isolation probe.
- Host scripts and `make` targets: `host-setup`, `secrets-init/import/unlock/set/list/rotate`, `prod-deploy` (pre-deploy backup, migrate, health wait, schema downgrade and previous-digest rollback on failure), `prod-up/stop/rollback/logs`, `ops-status`, `backup`, `backup-copy`, `backup-verify`, `restore`, `drill`, `migrate-host-export/import`, `host-wipe`, `stack-test`. Host profiles `mac`, `macmini`, `vm` (+ `ci`); launchd agents (stack at login, backup 03:30, drill monthly, optional drive copy) and systemd units/timers (`Persistent=true`), `cloud-init.yaml`.
- Worker: catch-up loop that defers the latest missed slot of each periodic task once after sleep (Procrastinate only looks back 10 minutes) and records it; `platform:heartbeat` pings Healthchecks.io every 5 minutes when the database and `/readyz` are healthy; `worker health` for the container health check. The API refuses to start with more than one process (in-memory rate limits).
- Tests: SecretStore and vault unit tests, Hypothesis catch-up tests, config tests for Compose, the secrets manifest, Serve, host profiles, launchd and systemd files, `dg_backup` and `ops_run` integration tests, drill checks against intact and damaged databases, manifest SQL equals the Python definition; `infra/scripts/e2e.sh` (CI job `stack`) runs the real stack: deploy, Rivera, backup, drill, a broken deploy that must roll back, stop/up, restore. shellcheck in `make lint`.
- Runbooks: `first-deploy.md`, `recovery-kit.md`, `backup-and-restore.md`, `backup-offsite-s3.md`; `host-migration.md` rewritten.

### Changed — M0.6
- Caddy dropped (TLS ends at the Tailscale sidecar); docs/02 no longer recommends automatic login (FileVault disables it); docs/02, 03 (ADR-012, ADR-020 items 9–11), 04, 06, 10 and 07 (rows M0.8, M0.9, M1.1, M1.13, M1.15, M3.1) updated. Dev compose and `make dev-env` include `dg_backup`.

### Added — M0.4 Identity & household (`docs/specs/M0.4.md`)
- `identity` context: Sign in with Apple from the iPhone (`POST /v1/auth/challenge`, `/v1/auth/apple/sign-in`) with an App Attest attestation verified against Apple's pinned root; opaque, hashed tokens (`dga_` access 15 min, `dgr_` refresh 30 days idle / 180 absolute); `POST /v1/auth/refresh` with an App Attest assertion on every call, rotation within a family and family revocation on reuse; `POST /v1/auth/sign-out`; `GET /v1/me`; `POST /v1/session/household`; `GET/DELETE /v1/devices`.
- Households for any user, several per user: `POST /v1/households` (with `Idempotency-Key`), `GET/PATCH /v1/household`, `GET/POST/PATCH /v1/persons`, `GET/POST /v1/consents`, `POST /v1/consents/{id}/revoke`. Role and permission checks (`owner`, `adult`, `viewer`, `advisor`); audit and outbox events on every change.
- Web console sign-in: Sign in with Apple on the web, `__Host-dg_console` cookie session, passkeys (user verification, step-up to add one, sign-count regression revokes), bare `/console` and `/console/passkeys` pages with a strict CSP, Origin checks on cookie requests.
- Migration `0002_identity` (reversible): `auth_challenge`, `auth_device`, `auth_session`, `webauthn_credential`, `idempotency_key`; `app_user.display_name/disabled_at`; consent kind check, one active consent per person and kind, revoke-only trigger; deferred "household keeps an owner" trigger. New database role `dg_auth` for pre-authentication lookups with column-limited grants.
- `python -m dollarguru.entrypoints.cli dev-token` (DG_ENV=dev only, Rivera users) and `python -m dollarguru.entrypoints.worker purge-auth`.
- Log redaction of tokens and cookies; per-IP rate limits; `DG_SIGNUP` and `DG_MAX_OWNED_HOUSEHOLDS`.
- Tests: unit and Hypothesis tests for the identity domain (now in the 100% coverage gate and Pyright strict), integration tests for sign-in, refresh, households, consents, console, passkeys, two-user and two-household isolation for the new tables, dev token and purge; an architecture test that only `entrypoints/` opens `dg_auth`.
- `oasdiff` breaking-change gate (`tools/openapi_breaking.sh`, in `make openapi-check` and CI job `api-contract`; label `api-breaking` to skip). API version 0.2.0, additions only.

### Changed — M0.4
- `current_principal` resolves real sessions (M0.3's stub always answered 401). `app_user` and `consent` can no longer be deleted by `dg_app`.
- CLAUDE.md #6 (user-scoped tables), docs/01 §3, docs/02 §4, docs/06 §1a, docs/03 ADR-020 items 8–9, docs/07 (M0.5 schedules `purge-auth`; M1.16, M0.8 rows), `.env.example`.
### Added — M0.5 Platform data (`docs/specs/M0.5.md`)
- Migration `0003_platform_data`: stable `key` on `institution`, `merchant` and system `category` rows; institution kind, country and routing checks (known adapters only, no `wallet`); `currency.name`; `fx_rate.source_ref`. Migration `0004_procrastinate`: Procrastinate 3.12.0 schema (vendored, a test keeps it equal to the installed library) with its functions revoked from PUBLIC. Both reversible.
- Database roles `dg_fx` (inserts and reads `fx_rate`, reads `currency`, nothing else) and `dg_queue` (Procrastinate tables only). `dg_app` can defer a job in its own transaction but cannot read or change jobs.
- System reference data in `dollarguru/refdata/`: 28 currencies (ISO 4217 minor units), 29 Canadian institutions with routing (Scotiabank, Tangerine, RBC `[plaid, file, email]`; Sun Life `[file]` until M1.3), a 91-row category taxonomy including one category per CRA T776 expense line, 143 merchants. `make refdata` / `python -m dollarguru.entrypoints.refdata load`: owner-run, idempotent, never deletes (retired keys are archived), audited on the system chain.
- Rulesets `dollarguru/rulesets/ca/2026/` (TFSA $7,000 and 2009–2026 history, RRSP $33,810 and 18%, excess allowance, FHSA $8,000/$40,000/carry-forward/15 years, DPSP, MP, YMPE, YAMPE; deadlines: RRSP 2027-03-01, T1 2027-04-30 and 2027-06-15, instalment dates) and a partial `ca/2027/` (TFSA $7,500, RRSP $35,390, pension limits). Every value cites a canada.ca page. Strict parser, content hash, `refdata rulesets` / `activate-ruleset`, typed `CaRuleSet`; golden tests for cumulative TFSA room ($109,000 / $116,500).
- Procrastinate worker: `python -m dollarguru.entrypoints.worker run`, task blueprints per context, transactional `platform.application.jobs.defer`, job arguments limited to ids, dates and short tokens. M0.4's auth purge runs hourly as `identity:purge_auth` (so `run` also needs `DG_DATABASE_URL_AUTH`).
- Bank of Canada FX: Valet client (fixed host, timeout, retries with backoff, 1 MiB cap, Decimal-only JSON), `platform:fx_refresh_boc` weekdays 17:15 Toronto and at worker start, catch-up from the last stored date, backfill from 2017-01-03, append-only with revised values audited; `worker fx-refresh [--since]`. `rate_on` lookup with 7-day fallback, inverse and cross through CAD.
- API: `GET /v1/fx/rates`, `GET /v1/reference/currencies`, `/institutions`, `/categories` (signed-in principal required).

### Changed — M0.5
- Rivera fixture uses the system category taxonomy; its own currency and category rows are gone and its fictional institutions get `fixture_` keys. The checker loads after `refdata`.
- `make dev` loads reference data and rulesets after migrating. **Existing dev volumes** were created without `dg_fx`/`dg_queue`: run `make dev-secrets` and re-run `infra/postgres/roles.sql` (or recreate the volume).
- docs/01 (reference keys, `fx_rate.source_ref`, roles), docs/02 (layout, scheduler), docs/04 (Procrastinate pin), seed and rulesets READMEs.

### Added — M0.3 Database baseline (`docs/specs/M0.3.md`)
- Alembic with hand-written SQL migrations (`backend/migrations/`); `0001_core` turns `docs/schema/001_core.sql` into the first migration with fixes F1-F13: shared system categories stay visible under RLS while only the seed writes them; RLS on `household`, `membership` and `app_user` (new `app.user_id` setting); policies use `app_household()`/`app_user_id()` so an unset setting on a pooled connection means "no rows", not an error; household-safe composite foreign keys (FK checks ignore RLS); provenance columns completed on `txn` and `balance_observation`; INV-01 deferred constraint trigger; append-only grants; database timezone UTC. Reversible.
- `email_route` table (ADR-022: forwarding or own-mailbox IMAP, per person, with consent and a connection) and `connection.person_id`; Apple Wallet taps land as `raw_record(kind='wallet_tap')` on a per-person `wallet` connection.
- Database roles `dg_owner`, `dg_app`, `dg_dispatcher` (`infra/postgres/roles.sql`); none can bypass RLS.
- Audit log as a per-household hash chain computed by the database under a per-chain lock; `platform.application.audit.record/verify`; `meta` refuses secret-looking keys and is size-capped.
- Transactional outbox: `db.outbox.emit` in the caller's transaction, `outbox_delivery` per consumer, and a dispatcher (`python -m dollarguru.entrypoints.worker dispatch`) with LISTEN/NOTIFY wake-up, per-consumer retries with backoff and dead-lettering.
- `dollarguru/db/`: async SQLAlchemy 2.1 + psycopg 3 engine, `household_scope`/`user_scope`/`system_scope` sessions, `MoneyAmount`/`CurrencyType`/`ScaledDecimal` columns that refuse floats, `money_composite`, `ProvenanceColumns`, FastAPI `household_session` dependency.
- API skeleton (`entrypoints/api.py`): `GET /healthz`, `GET /readyz`; first `openapi/openapi.json` with `make openapi` / `make openapi-check`.
- Dev database: `infra/compose.yaml` (Postgres 17, loopback only, generated secrets), `make dev`, `make dev-env`, `make migrate`, `make schema`; `seed/tools/check_rivera.py` loads into the migrated schema under RLS (`--variant`, `--no-platform`, `--skip-if-loaded`).
- `docs/schema/current.sql`, a generated schema snapshot kept current by a test; `001_core.sql` is frozen.
- 80 integration tests on real Postgres 17 (testcontainers or `DG_TEST_DATABASE_URL`): a catalogue test that every table is global or RLS-protected, a two-household isolation test generated for every household table, the F1-F6 fixes, INV-01, privileges, email routes, audit chain under concurrency and tampering, outbox delivery and retries, migration round trip, API. New CI job `integration`; `make check` runs it.
- Import-linter: `db` imports only `core`; `core`, `engines` and every `domain` layer may not import `db` (or SQLAlchemy/FastAPI in `domain`).

### Changed — M0.5
- docs/01 (Connection.person_id, EmailRoute.connection_id required, audit and outbox details, tenancy note), docs/02 §4 (`db/` package and its import rules).

### Added — M0.2 Core primitives (`docs/specs/M0.2.md`)
- `core/money.py`: immutable `Money(amount_minor: int, currency: Currency)`. Refuses floats, bools and Decimals; stays within PostgreSQL BIGINT; same-currency arithmetic and ordering only (`CurrencyMismatchError` otherwise); `Money.of` refuses extra decimals unless a `Rounding` is named; `scale(factor, rounding)`; largest-remainder `allocate` that always sums exactly (INV-01); JSON as `{"amount": "123.45", "currency": "CAD"}`.
- `core/currency.py`: `Currency` with ISO 4217 minor units and an immutable `CurrencyRegistry` (built-in default until M0.5 loads the DB table).
- `core/decimals.py`: `Rounding` modes with no default, declared scales matching the DDL (`FX_RATE` 18,10, `UNIT_PRICE` and `QUANTITY` 20,8, `INTEREST_RATE` 9,6, `CONFIDENCE` 4,3), `quantize`, `ensure_fits` and a float-refusing `to_decimal`, all in a local decimal context.
- `core/fx.py`: `FxRate` (1 base = rate quote, BoC convention) with `FxSource`, `inverse()`, `cross()` through a shared currency (same date and source required, legs kept in `derived_from`), and `convert()` that rounds once and keeps the rate on the result (`Converted`).
- `core/provenance.py`: `DataSource` and `Certainty` (tested against the SQL enums), FR-288 labels, `Provenance` value object and `ProvenanceFields` Pydantic mixin with UTC-normalised timestamps.
- `core/ids.py` (UUID v7 typed ids, `SystemIdGenerator`; a reproducible `SeededIdGenerator` for tests in `backend/tests/support/`), `core/clock.py` (`Clock`, `SystemClock`, `FixedClock`, `SteppingClock`; "today" in America/Toronto), `core/hashing.py` (canonical JSON and `inputs_hash`), `core/engine.py` (`EngineResult` with `engine_version` and `inputs_hash`), `core/money_json.py` (`MoneyField` Pydantic type), `core/errors.py`.
- Unit and Hypothesis property tests for core (allocation sums, FX rounding bound ≤ 0.5 minor unit, round-trip bounds, hash stability); `make test` now also requires 100% coverage of `core/`.
- Ruff banned-API rules extended to `core/` (only `clock.py` and `ids.py` may read the clock or make ids); pydantic added as the first runtime dependency.

### Changed — M0.5
- `docs/02` §4 code layout now matches `docs/04` §5 (`backend/src/dollarguru/`); Money and FX live in `core/`, not `engines/`.

### Added — M0.1 Repo & tooling (`docs/specs/M0.1.md`)
- Monorepo layout from `docs/04` §5: `backend/src/dollarguru/{core,engines,contexts/*/{domain,application,infrastructure},entrypoints,rulesets}` and `backend/tests/{unit,property,golden,integration,evals,architecture}`.
- `uv` workspace on Python 3.14 with a locked dev toolchain: Ruff, Pyright (strict in `core/` and `engines/`), pytest, pytest-cov, Hypothesis (`dev` and derandomized `ci` profiles), import-linter, pre-commit, bandit, pip-audit.
- Ruff banned-API rules: no `Decimal.from_float` anywhere; no wall clock, unseeded randomness or `uuid4` in `engines/`.
- Generated import-linter contracts (`tools/gen_import_contracts.py` → `.importlinter`): engines are pure, core is a leaf, per-context layers, domain imports only core and engines, contexts reach each other only through `application`, INV-10 package ban.
- INV-10 checker `tools/check_money_movement.py` with rules in `tools/money_movement_denylist.toml`: bans payment/trading SDKs in `uv.lock`, Plaid money-movement and Auth modules, endpoint names (`transfer_create`, `payment_initiation_*`, `auth_get`, …) and Plaid products `transfer`, `payment_initiation`, `signal`, `auth`. No inline suppressions.
- Architecture tests prove each contract and checker rule fails on a planted violation.
- `Makefile` (`setup`, `check`, `lint`, `fmt`, `type`, `arch`, `contracts`, `test`, `test-golden`, `evals`; `dev`, `migrate`, `openapi` stubbed until M0.3/M0.4), pre-commit hooks incl. gitleaks.
- GitHub Actions `backend.yml` (lint, type, architecture, test) and `security.yml` (pip-audit, bandit; weekly), Dependabot for uv and actions, CODEOWNERS for the rule files.

### Added
- `seed/rivera_household.yaml`: synthetic Rivera household fixture that reproduces the PRD v2.1 mockup numbers, with an `expectations` list (arithmetic vs engine-derived) and notes where the mockups disagree with each other or with 2027 CRA limits.
- `seed/tools/check_rivera.py`: checks the fixture's structure and arithmetic and, with `--dsn`, loads it into Postgres using `docs/schema/001_core.sql`.

### Changed — M0.5
- Backend runtime moved from Python 3.13 to 3.14 (docs 02, 03, 04 updated).
- The AI agent and orchestrator are renamed **Guru** (formerly "AI CFO" / "CFO orchestrator") in the docs, README, CLAUDE.md and PRD v2.2 (v2.1 archived).
- Fast spend signals (ADR-022): Apple Wallet taps via the Shortcuts *Transaction* automation are primary; bank-alert email is optional and configured per person (`EmailRoute`: forwarding address by default, own-mailbox IMAP optional). `data_source` gains `wallet_tap` in `docs/schema/001_core.sql`.
- Deployment modes (ADR-023, `docs/10-deployment-modes.md`): local Mac (default) and AWS `ca-central-1`, with monthly cost estimates; optional milestone M0.9.

### Added — M0.7 iOS shell (`docs/specs/M0.7.md`)
- `GET /v1/sync`: the app's change feed. Full snapshot (paged by key) without a cursor, then incremental pages; rows are typed per entity (household, person, membership, account, account_ownership, consent, currency, institution, category, fx_rate) and deletes are key objects. The cursor is an xid8 watermark below the snapshot's xmin, so out-of-order commits are never skipped; an epoch (row + cluster `system_identifier`) makes restored servers answer `410 sync_reset_required`.
- Migration `0007_sync` (reversible): append-only `sync_change` log written only by `sync_log` triggers (SECURITY DEFINER), RLS to the caller's household plus system rows; `sync_epoch` and `sync_rotate_epoch()` (owner only).
- Tests: cursor and paging unit tests, a Hypothesis model of concurrent transactions proving the replayed cache always equals the server, integration tests for scoping, isolation, append-only log, out-of-order commits and stale cursors.

- iOS app `ios/` (XcodeGen, iOS 26, Swift 6 strict): DGKit packages `DGDesign` (tokens from the PRD + checked dark palette, cards, empty states, privacy cover), `DGModels` (`Money` as Int64 minor units with exact decimal-string parsing; Decimal rates), `DGAPI` (client generated from a generator-compatible copy of `openapi/openapi.json` that `make openapi` writes and `make openapi-check` verifies; bearer middleware with one serialized refresh on 401; ephemeral URLSession), `DGStore` (GRDB cache with file protection `complete`, atomic page apply, 410 → wipe and resync), `DGAuth` (Sign in with Apple, App Attest registration and refresh assertions, simulator software key in Debug only, Keychain refresh token behind `.biometryCurrentSet`, Face ID with no passcode fallback, 60 s re-lock), `DGFeatures` (sign in, lock, five tabs, Home with USD/CAD rate and offline banner, Settings with device sign-out).
- Swift Testing suites (money parsing, contrast, sync engine, refresh client data matching the server byte for byte) and snapshot tests for Home, placeholders, lock and privacy cover (light, dark, accessibility size).
- CI workflow `ios` (tokens and INV-10 scan on Linux; build, SwiftLint and tests on `macos-26`; never signs). `tools/check_ios_inv10.sh`. Runbook `docs/runbooks/ios-release.md`.

### Changed — M0.7
- `DG_APPLE_BUNDLE_ID` is now `app.dollarguru.ios` (domain dollarguru.app); web Services ID `app.dollarguru.web`.
