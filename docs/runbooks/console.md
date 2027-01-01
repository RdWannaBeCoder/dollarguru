# Web console: operator's manual

The console is DollarGuru's web app for the desk: household settings, people, consents, signed-in
phones, passkeys, the household audit log and, for operators, the system pages (health, jobs and
the system audit chain). It runs inside the `api` service at `https://<DG_WEB_ORIGIN>/console`
(today `https://dollarguru.<tailnet>.ts.net/console`, reachable only on your tailnet).

Design: `docs/specs/M0.8.md`. Sign-in design: `docs/specs/M0.4.md` §3.3.

## 1. Configuration

| Setting | What it is | Needed for |
|---|---|---|
| `DG_WEB_ORIGIN` | The console's https origin; also the passkey RP ID host | everything |
| `DG_APPLE_WEB_SERVICES_ID` | Sign in with Apple Services ID for the web | first sign-in, recovery |
| `DG_DATABASE_URL` | `dg_app` | household pages |
| `DG_DATABASE_URL_AUTH` | `dg_auth` | sign-in |
| `DG_DATABASE_URL_OPS` | `dg_ops`: read-only, system data only | Health, Jobs, System audit |
| `DG_DATABASE_URL_JOBCTL` | `dg_jobctl`: can only retry or cancel a job | Retry and Cancel buttons |

Without `DG_DATABASE_URL_OPS` the operator pages answer 503; without `DG_DATABASE_URL_JOBCTL` only
the two job buttons do. `make dev-env` prints all URLs for the dev database. The roles come from
`infra/postgres/roles.sql` (one password each, `dg.ops_password` and `dg.jobctl_password`).

## 2. Signing in

1. Open `/console`. You are sent to **Sign in**.
2. The first time, choose **Sign in with Apple**. This creates or finds your DollarGuru user.
3. Within 5 minutes, open **Passkeys** and **Add a passkey** (Touch ID, iCloud Keychain or a
   security key). Adding a passkey always needs a sign-in in the last 5 minutes.
4. From then on, use **Sign in with a passkey**.

A console session lasts 12 hours at most and ends after 1 hour without use. **Sign out** (top
right) ends it at once. Lost a passkey? Sign in with Apple and remove it on the Passkeys page.

## 3. Everyday pages (every signed-in user)

| Page | What you can do |
|---|---|
| Home | See your household and role; links to everything else |
| Household | Rename the household (owners), add people, grant and revoke consents |
| Transactions, Review, Rules, Categories, Activity (M1.8) | Search and edit transactions, sort what needs you, manage rules and your own categories, undo a change ([categorization.md](categorization.md)). Viewers can only look |
| Budgets (M1.9) | Planned against spent, past periods, create and change budgets, and what a transaction counts in ([budgets.md](budgets.md)). Viewers can only look |
| Audit | The household's own audit log (owners only), with **Verify the hash chain** |
| Devices | See the phones signed in to your account; **Sign out this phone** if one is lost |
| Passkeys | List, add and remove your passkeys |
| Connections (M1.1) | Each bank connection's status, **Sync now**, **Disconnect**, possible duplicates, link suggestions and data-quality findings ([connections.md](connections.md)) |

Forms are safe to submit twice: each carries a one-time key, so a double click makes one change.

## 4. Operators

An operator looks after the system: is the worker running, are jobs failing, are backups fresh.
**Being an operator gives no access to any household's data.** Operators see job names and
states (never job arguments), outbox counts (never payloads), the system audit chain (never a
household's chain) and health checks.

### 4.1 Making someone an operator

Only the database owner role can do this, from a shell on the host. No web page can.

```sh
# Find the user id: the person signs in once, then (as owner) look it up, or read it on /v1/me.
export DG_DATABASE_URL_OWNER=postgresql://dg_owner:...@127.0.0.1:5432/dollarguru
uv run python -m dollarguru.entrypoints.cli operator grant --user <user-uuid> --note "Rahul, host admin"
uv run python -m dollarguru.entrypoints.cli operator list
uv run python -m dollarguru.entrypoints.cli operator revoke --user <user-uuid>
```

Each grant and revoke is written to the system audit chain (`ops.operator_granted`,
`ops.operator_revoked`). A revoke takes effect on the operator's next page load.

### 4.2 The passkey check

Operator pages need a **passkey** check in the last 15 minutes. Signing in with a passkey counts;
Sign in with Apple alone does not. When it has expired you are sent to **Confirm it's you**: touch
your passkey and you return to the page you asked for. Every operator page view is recorded in
the system audit chain (`ops.view`).

### 4.3 Health

One panel per check, refreshed every 30 seconds. Green = fine, amber = look soon, red = act now.

| Panel | Green | Amber | Red | What to do when not green |
|---|---|---|---|---|
| Database | schema at the build's revision | | schema behind or ahead | Run `make migrate` (or the deploy's migrate step); check the deploy log |
| Worker | heartbeat within 2 min | 2–10 min | over 10 min or none | Check the `worker` container (`docker compose logs worker`); restart it |
| Job queue | nothing overdue, no failures in 24 h | a failure in 24 h, or oldest due job 15–60 min late | oldest due job over 1 h late | Open **Jobs**, filter `failed`, read the task; retry once the cause is fixed |
| Periodic tasks | each ran within 1.5 intervals | one is overdue | | Usually the Mac slept; the worker catches up on wake. Persistent: check worker logs |
| Outbox | no backlog over 5 min | 5–15 min | over 15 min | Check the `dispatcher` container |
| Exchange rates | Bank of Canada rate within 1 business day | 2–4 business days old | 5+ or none | Bank holidays cause amber; otherwise run `worker fx-refresh` and read its log |
| Backup / Restore drill | last backup ok within 26 h, drill within 35 days | never run | failed or too old | See `docs/runbooks/host-migration.md` and the M0.6 backup runbook. Shows "not set up" until M0.6 is installed |

### 4.4 Jobs

Counts by state for the last hour, day and week; a filterable list of jobs (newest first).

- **Retry** appears on a `failed` job. It puts the job back in the queue to run now (its attempt
  count goes up by one). Fix the cause first, or it will fail again.
- **Cancel** appears on a `todo` job (it is cancelled at once) or a `doing` job (the worker is asked
  to stop it; the job ends as `aborted` once the worker notices).
- Both ask you to confirm, need the 15-minute passkey check, and are written to the system audit
  chain (`ops.job_retried`, `ops.job_cancelled`) with your user id and the task name.
- If a button answers "no longer failed" or "no longer waiting or running", the job changed state
  meanwhile; reload the page.

### 4.5 System audit

The system chain: events that belong to no household, such as reference-data loads, FX revisions, operator
grants, job actions and operator page views. Filter by action, actor or target. **Verify the hash
chain** recomputes every row's hash in the database and reports "Intact" or the first broken row.
A broken chain means someone changed the database outside the app: stop, keep the host as it is,
restore the latest backup into a drill project and compare.

### 4.6 Sync and notices (M1.1)

**Ops > Sync** shows connectivity job counts, the last scheduler run and the `/v1/sync` compaction
horizon. **Ops > Notices** posts and ends institution notices. Both are described in
[connections.md](connections.md) §5–§6.

## 5. Security notes

- Strict Content-Security-Policy (no inline script or style), `no-store` caching, no framing.
- Every write needs the console cookie (`SameSite=Strict`), the console's `Origin`, and a CSRF
  token derived from the session cookie.
- htmx is vendored and pinned (`backend/src/dollarguru/entrypoints/http/console_ui/static/`), loaded
  with Subresource Integrity, with `eval` and inline scripts turned off.
- The operator roles: `dg_ops` is read-only by default and column-limited; `dg_jobctl` can only run
  `ops_retry_job` and `ops_cancel_job`. Neither can read a household's data.

## 6. Troubleshooting

| Symptom | Likely cause |
|---|---|
| "web sign-in is not configured" | `DG_APPLE_WEB_SERVICES_ID` missing |
| Passkey prompt never appears | Wrong origin: open the console at exactly `DG_WEB_ORIGIN` |
| "reload the page" (403 `bad_csrf`) | The session changed (signed in elsewhere or expired); reload |
| Operator pages answer 403 `operator_only` | No active operator grant (§4.1) |
| Operator pages answer 503 | `DG_DATABASE_URL_OPS` (or `_JOBCTL` for buttons) not set |
