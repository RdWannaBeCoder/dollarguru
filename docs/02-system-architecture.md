# 02 · System Architecture

**Status:** v1.0 · Dec 12, 2026
**Shape:** a modular monolith in Python, one PostgreSQL database, a native iOS app, a small web console, and an MCP server. It is self-hosted on your Mac for Phases 0–4 (personal use), packaged so it can move to another Mac, a Mac mini or a cloud VM without code changes (ADR-021). Every external dependency sits behind an interface, so moving to managed cloud services at distribution time changes configuration, not code.

---

## 1. Context (C4 level 1)

```mermaid
flowchart LR
    U["You / household members<br/>(iPhone)"]
    D["You at the desk<br/>(Mac: web console, Claude Desktop/Code)"]
    A["Accountant (Phase 4)<br/>read-only grant"]
    DG["DollarGuru platform"]
    P["Plaid (Trial, 10 items)<br/>banks and cards"]
    Q["Scotiabank · Tangerine · RBC<br/>(via Plaid; statement fallback)"]
    W["Sun Life group RRSP<br/>(Plaid or my Sun Life export)"]
    F["Statement files<br/>CSV / OFX / QFX / PDF"]
    E["Per-person email routes<br/>(forwarding address or own IMAP)<br/>bank alerts, receipts"]
    B["Bank of Canada Valet<br/>FX rates"]
    M["Fund unit prices<br/>(provider holdings / statements)"]
    L["Anthropic API<br/>(Claude models)"]
    APN["Apple Push (APNs)"]
    CRA["Certified tax software<br/>(filed by you; Phase 4)"]

    U <--> DG
    D <--> DG
    A --> DG
    DG --> P & Q & W & B & M & L
    F --> DG
    E --> DG
    DG --> APN --> U
    DG -- "filing pack" --> CRA
```

**There are no outbound money-movement integrations, by design.** Every external data scope is read-only (INV-10).

---

## 2. Containers (C4 level 2)

```mermaid
flowchart TB
    subgraph Device["iPhone"]
        IOS["iOS app (SwiftUI)<br/>GRDB cache, Face ID lock"]
        WID["Widgets / App Intents"]
        SHR["Share + camera extension<br/>(on-device Vision OCR)"]
        NSE["Notification service ext."]
    end
    subgraph Mac["Your Mac"]
        WEB["Web console (browser)"]
        CC["Claude Desktop / Claude Code<br/>(MCP client)"]
    end
    subgraph VM["Host: your Mac now (portable) — Docker Compose — Tailscale only"]
        CADDY["Tailscale sidecar node<br/>(Serve: HTTPS on 443)"]
        API["api — FastAPI<br/>REST + OpenAPI, auth, console"]
        AGENT["agent — FastAPI<br/>Guru orchestrator, chat SSE"]
        MCP["mcp — MCP server<br/>(read-only tools)"]
        WRK["worker — Procrastinate<br/>sync, projection, detectors, snapshots"]
        SCH["periodic jobs + catch-up<br/>(inside worker run)"]
        PG[("PostgreSQL 19<br/>RLS, pgcrypto")]
        FS[("Document store<br/>encrypted files")]
        VAULT[("Secrets vault<br/>age-encrypted")]
    end
    BK[("Offsite backup<br/>S3-compatible, CA region")]

    IOS & WID & SHR --> CADDY
    WEB --> CADDY
    CC --> MCP
    CADDY --> API & AGENT
    API --> PG & FS
    AGENT --> PG
    MCP --> PG
    WRK --> PG & FS & VAULT
    SCH --> WRK
    PG -. "restic, nightly" .-> BK
    FS -. "restic, nightly" .-> BK
```

| Container | Responsibility | Tech |
|---|---|---|
| **api** | Auth, REST resources for every context, file upload, Plaid link sessions (M1.3; no webhooks), the OpenAPI contract, the web console (server-rendered pages) | Python 3.14, FastAPI, Pydantic v2, SQLAlchemy 2, Jinja2 + HTMX for the console |
| **agent** | Guru, the conversational agent: session handling, tool routing, streaming answers (SSE), approval requests, insight narration | Same codebase, separate process; Anthropic Python SDK / Claude Agent SDK |
| **mcp** | Read-only MCP tools over the same application services (Module 27, pulled forward) | Official MCP Python SDK, streamable HTTP; stdio shim for Claude Desktop |
| **worker** | Background jobs: connector syncs, raw-to-ledger projection, categorization, recurring detection, budget/forecast recompute, insight detectors, snapshots, price/FX fetch, email polling, document extraction, notification dispatch | Procrastinate (Postgres-backed queue), same codebase |
| **scheduler** | Cron-like periodic tasks | Procrastinate periodic tasks, run inside the worker (`worker run`); each periodic job computes what is missing from data, so a host that slept catches up (M0.5) |
| **PostgreSQL** | System of record. RLS by `household_id`; JSONB for raw payloads; optional pgvector later for document search | PostgreSQL 19 |
| **Document store** | Original documents and statements, encrypted per file | Local volume behind a `BlobStore` interface (S3 in AWS mode, ADR-023) |
| **Secrets vault** | Provider tokens (Plaid access tokens), API keys | age-encrypted file + in-memory decryption; `SecretStore` interface (Secrets Manager + KMS in AWS mode, ADR-023) |
| **iOS app** | All PRD screens; local read cache; capture; notifications; widgets | Swift 6, SwiftUI, Swift Charts, GRDB, swift-openapi-generator client, VisionKit/Vision |

**One codebase, several processes.** `api`, `agent`, `mcp`, `worker` and `scheduler` are entry points of one Python package (`dollarguru`), started with different commands. This is the cheapest architecture to build with Claude Code and to run on one VM. The context boundaries in §4 keep a later split possible.

---

## 3. Key runtime flows

### 3.1 Ingestion pipeline (Modules 1, 2, 4, 16)

```mermaid
sequenceDiagram
    autonumber
    participant S as scheduler
    participant W as worker
    participant A as SourceAdapter
    participant DB as Postgres
    S->>W: sync_connection(conn_id) (every 6 h ± jitter, app open, pull-to-refresh, or a follow-up after a link or manual sync; no webhooks)
    W->>A: fetch(cursor)
    A-->>W: page: raw items + accounts + cursor
    W->>DB: per page, one transaction: seal + INSERT raw_record ON CONFLICT DO NOTHING, project, upsert txn / balance_observation, commit cursor
    W->>W: project(raw → Transaction / Holding / Balance)
    W->>W: dedupe (dedupe_key, pending→posted, possible duplicates held for review)
    W->>DB: SyncRun(outcome, counts), data-quality findings, next_sync_at
    W->>DB: OutboxEvent(TransactionsChanged: accounts and days)
    W->>W: outbox consumer → job ledger:classify (one at a time per household)
    W->>W: transfer pairing (equal amounts, same currency, up to 5 days apart, own accounts)
    W->>W: categorize (link → rules → bank wording → merchant default → provider's category → Claude suggestion)
    W->>DB: TransactionAnnotation versions + TransferLinks
    W->>W: outbox consumer → recompute RecurringSeries, Forecast (budgets are calculated when read)
    W->>W: detectors → FinancialEvent → Insight (dedupe, severity)
    W->>W: notifier → APNs (respecting budget and quiet hours)
```

- **As built in M1.1** (`contexts/connectivity`, spec `docs/specs/M1.1.md` §13): the scheduler task (`connectivity:schedule_syncs`, every 5 min, role `dg_sched`) defers `sync_connection` for due connections with a per-connection queueing lock, so a connection never syncs twice at once. Each page commits with its cursor, so a crash resumes after the last committed page (NFR-034). Raw payloads are sealed with the household's data key (ChaCha20-Poly1305, AAD bound to the row). Only the worker holds `kek_v1`; the API process never decrypts. A failure maps to a normalised `ErrorCode`, the status engine sets the connection's status and backoff, and the adapter offers a repair. `reproject` rebuilds a connection's ledger rows from its raw records (after a parser or sign fix) with the same transaction ids. `sync_change` rows older than 30 days are compacted daily (`dg_compact`), and a `/v1/sync` cursor below the horizon gets 410.
- **Fast spend signals (ADR-022)** fill the hours between Plaid syncs. Neither is a source of record: each becomes a `RawRecord` that the dedupe step later matches to the provider or statement transaction (amount, card, merchant similarity, ±2 days), and unmatched signals expire into a review list after 10 days.
    - **Apple Wallet taps (primary).** iOS lets no app read another app's notifications, so the bank apps' push alerts can't be used. Instead, each person adds the Shortcuts *Transaction* automation ("when I pay with any Wallet card") pointing to DollarGuru's App Intent *Log card purchase*. The intent receives the amount, merchant and card name and posts them to `/v1/signals/wallet-tap` as `RawRecord(kind=wallet_tap, source=wallet_tap)`. It covers Apple Pay only: physical-card and card-number purchases and e-Transfers are not seen, and the automation does not always fire. A card-name → account mapping is set once in the app.
    - **Bank alert emails (optional, per person).** For card and e-Transfer alerts that Wallet can't see, through the person's `EmailRoute` (§3.4).
- **Categorization order** is deterministic: (0) a person's edit, never overwritten, (1) a linked transfer, (2) your rules, including learned ones you accepted, in your order, (3) the bank's own wording (`refdata/descriptor_patterns.yaml`), (4) merchant default, (5) the provider's category when the provider is confident, (6) a model suggestion, (7) nothing: Review. All steps are built (M1.8, `docs/runbooks/categorization.md`). The model step is a Claude Haiku call made by the worker (`ledger:suggest_categories`), off until each person agrees, batched and cached per normalized description. Its answer is a version with step `claude` that needs review, so it stays a suggestion until a person confirms it or a rule covers it.
- **Recurring detection** groups by merchant and normalized amount, fits a cadence (weekly to annual) by interval statistics, and needs three or more occurrences or user confirmation. Its tolerance absorbs price changes, and a price change raises a `price_increase` event (FR-063).

### 3.2 Proactive loop (Module 20, Module 14)

```mermaid
flowchart LR
    EV["FinancialEvent<br/>(scheduled + detected)"] --> DET["Detectors<br/>(pure rules, versioned)"]
    DET --> CAND["Insight candidates<br/>facts computed by engines"]
    CAND --> RANK["Rank + dedupe + budget<br/>(severity × value × urgency)"]
    RANK --> NARR["Narrate (Phase 3)<br/>Claude writes title/body<br/>from facts only"]
    NARR --> CHK["Faithfulness check<br/>numbers ⊆ facts"]
    CHK --> FEED["Insight feed / weekly digest"]
    CHK --> PUSH["Push if urgent<br/>and within budget"]
```

- **Detectors are code, not prompts.** Examples: GIC matures in ≤ 30 days with no decision recorded; projected balance below the buffer within 14 days; subscription price up by more than 5%; duplicate charge; TFSA over-contribution risk; RRSP deadline within 30 days with room > 0 and a positive marginal-rate delta; rental NOI down more than 15% vs the trailing 6 months; a slip expected but not received by the end of March.
- Before Phase 3, insights use **templates** (`"{instrument} at {institution} matures on {date}: {amount}"`). Phase 3 swaps in LLM narration without changing the detectors.
- **Weekly digest**: a scheduled job composes the top-N open insights, the week's spending and upcoming events into one notification plus an in-app page.

### 3.3 Conversational agent (Module 14, 15)

```mermaid
sequenceDiagram
    autonumber
    participant App as iOS app
    participant AG as agent
    participant C as Claude (Anthropic API)
    participant T as Tool layer (application services)
    participant DB as Postgres
    App->>AG: POST /chat (question, session)
    AG->>AG: consent check, load context card (household summary, ~2–4k tokens)
    AG->>C: system + context card + tool schemas + history
    loop until answer
        C->>AG: tool_use(get_cashflow_forecast, ...)
        AG->>T: call (household-scoped, read-only by default)
        T->>DB: query / run engine
        T-->>AG: result + facts
        AG->>C: tool_result
    end
    C-->>AG: answer draft (cites tool results)
    AG->>AG: faithfulness + advice-perimeter checks
    AG-->>App: stream answer + sources + proposed actions (ApprovalRequests)
```

The agent's tools are the same application services the REST API uses. The full design is in `05-ai-agent-design.md`.

### 3.4 Documents (Modules 13, 22)

1. On the phone, VisionKit's document camera captures the image. Vision text recognition (on-device, free) produces raw text and a first guess at the type.
2. The app uploads the image or PDF plus the on-device text. The server stores the encrypted original (`Document`).
3. The worker extracts structure. Known layouts (Canadian slips: T4, T5, T3, T5008, RRSP receipts; your own bank statements) use **template parsers built from samples**. Other documents use Claude vision with a JSON schema. Each field gets a confidence, and anything below threshold goes to `needs_review`.
4. A matcher proposes `EvidenceLink`s: receipt ↔ transaction (amount, date ± 5 days, merchant similarity), slip ↔ tax profile.
5. Email (Module 22, ADR-022): bank alert emails are an optional extra signal next to Wallet taps (§3.1), and receipts and bills are the main use. Email is configured **per person, not per device and not once per install**. Each person adds one or more `EmailRoute`s in the app (Settings → Email alerts). Only the backend worker ever reads mail; phones never poll IMAP.
    - **Forwarding route (default).** The person gets a private, rotatable address and adds a filter in their own Gmail, Outlook or iCloud that forwards only bank alerts and receipts to it. In local mode the address is a plus-address on one household-owned mailbox (`dg.inbox+<token>@…`), and the worker polls that mailbox over IMAP and routes each message by the `<token>` in `Delivered-To`/`To`. In AWS mode it is `<token>@in.<your-domain>` on SES email receiving, which writes the raw message to S3 and enqueues a job. The same `EmailRoute` table and parsers serve both.
    - **IMAP route (optional).** The person connects their own mailbox. The app sends the login once over TLS to the API, which stores it through `SecretStore` as a `Connection(adapter=email)`; the device keeps nothing. The worker reads only the chosen label or folder and only allowlisted senders. Gmail works with an app password (2-Step Verification on); Outlook.com requires OAuth for IMAP, so that provider waits for an OAuth flow. Google's restricted-scope review makes this route personal-phase only unless OAuth verification is done at the Distribution Gate.
    - **Setup and verification.** Gmail and Outlook send a confirmation message to a new forwarding address. The worker classifies it as `forwarding_verification` and shows the code in the app for the person to enter. It never clicks links. A "Send test" button confirms the route end to end.
    - **Processing.** Each accepted message becomes an `EmailIngest` tagged with `person_id` and `email_route_id`. Bank alerts become `RawRecord(kind=email_alert)`, a near-real-time signal that is reconciled later against provider or statement data. Receipts and bills become Documents. Messages from senders outside the route's allowlist are dropped and counted, not stored.

### 3.4a Statement import as built (M1.2, `docs/specs/M1.2.md` §13)

1. **Upload** (app, share sheet, console or `POST /v1/documents`): the API seals the bytes to the worker's intake key, writes them under `blobs/intake/`, creates an `ImportBatch` (`parsing`) and queues `connectivity:parse_import`. The API holds no key that can open the file.
2. **Parse** (worker): open the upload, reject a file already imported (keyed content hash), store it as a `Document` sealed with the household key, then parse it in the sandbox child (format detection → CSV profile or saved mapping, OFX/QFX, QIF, or PDF template). Account numbers become keyed hashes plus the last 4 digits. The result and its statement checks (opening + rows = closing, running balances) go into `Extraction`; the batch asks for what is missing (date format, column mapping, which account each file account goes to, or consent to send an unknown PDF to Claude).
3. **Claude (optional, per file)**: `connectivity:extract_import` sends the PDF to Claude with a JSON schema, checks every amount against the PDF's text layer, records the cost, and always leaves the result for review.
4. **Commit**: the batch gets a `seq` on the person's `file` connection for that institution, and `run_sync(trigger='import')` projects its rows through the M1.1 pipeline (`FileAdapter` reads committed batches after the cursor). Row ids are stable across files, so a re-export or an overlapping file adds only new rows.
5. **Undo**: voids the transactions and statement balances that only this batch vouches for, while none of them has a note, split or transfer link.

Manual accounts, dated balances and manual transactions (FR-005) are written by `ledger.application.manual` and meet imported rows in duplicate review.

### 3.5 Tax (Module 12, Phase 4)

```mermaid
flowchart LR
    SL["Slips (documents / manual)"] --> TP["TaxProfile (person, year, CA-ON)"]
    LED["Ledger: tax-tagged txns,<br/>donations, medical, childcare, rental"] --> TI["TaxItems<br/>eligible / potentially / not"]
    ACB["ACB engine (T5008, cap gains)"] --> TP
    FI["Fixed-income engine<br/>(annual accrual)"] --> TP
    ROOM["Contribution room"] --> TP
    TI --> TP
    TP --> ENG["tax_ca engine<br/>(RuleSetVersion for year)"]
    ENG --> EST["TaxEstimate (T1 lines)"]
    EST --> PACK["FilingPack<br/>line-by-line worksheet + slip summary"]
    PACK --> YOU["You enter/import into<br/>NETFILE-certified software"]
```

---

## 4. Code structure (backend)

```
backend/src/dollarguru/          # Python package (uv workspace member; repo layout in docs/04 §5)
  core/                          # money, currency, decimals, fx, ids, clock, errors, provenance,
                                 # hashing (M0.2). Pure: no I/O
  db/                            # shared persistence plumbing (M0.3): engine, household-scoped
                                 # sessions (RLS settings), Money/Provenance columns, outbox emit
  contexts/
    identity/                    # A
    connectivity/                # B  + adapters/{plaid,questrade,wealthsimple,files,email,...}
    ledger/                      # C
    planning/                    # D
    wealth/                      # E
    tax/                         # F  + jurisdictions/{ca,us,xborder}
    documents/                   # G
    intelligence/                # H  + detectors/, narration/, agent/
    platform/                    # I  (audit, outbox, fx + BoC Valet job, reference data, jobs)
  engines/                       # PURE functions, no I/O, no DB, 100% unit + property tested
    categorize.py recurring.py transfers.py dedupe.py
    budget.py forecast.py debt.py
    fixed_income.py amortization.py acb.py rental.py
    networth.py retirement.py room.py
    tax_ca/ (federal.py, provinces/on.py …, credits/, slips/)
    tax_us/ (Phase 5)  xborder/ (Phase 6)
  entrypoints/ api.py agent.py mcp.py worker.py scheduler.py cli.py
    http/                        # FastAPI routers, schemas, problem errors, identity wiring (M0.4)
  refdata/ *.yaml                               # system currencies, institutions, categories, merchants (M0.5)
  rulesets/ ca/2026/*.yaml ca/2027/*.yaml …     # versioned rule data with source citations (M0.5)
backend/tests/  unit/ property/ golden/ integration/ e2e/ evals/ architecture/ support/
ios/    DollarGuru.xcodeproj (SwiftUI app, extensions, Packages/DGKit)
infra/  compose.yaml (dev), compose.prod.yaml, compose.drill.yaml, secrets-manifest.yaml, postgres/, tailscale/, hosts/, scripts/, tofu/ (M0.9)
docs/   (this pack)
```

**Layering rules (enforced with `import-linter`):**
- `engines/*` imports nothing from `contexts/*`, does no I/O, and keeps no global state. These are pure, deterministic functions that take `Money`/`Decimal` and return the same.
- `contexts/<x>/domain` imports only `core` and `engines` (never `db`, SQLAlchemy or FastAPI).
- `db/` imports only `core`; `core` and `engines` never import `db`.
- One context never imports another context's `infrastructure`. Cross-context calls go through `application` services or outbox events.
- No module may import a payment, transfer or trading SDK (INV-10).
- Only `entrypoints/` (process wiring) opens the `dg_auth` connection or builds `SqlAuthLookup` (architecture test). `dg_auth` is the narrow pre-authentication role: it can look up a user by `apple_sub`, a session or refresh token by hash, a passkey by credential id, and consume challenges, all before `app.user_id` is known. Every other read and write runs as `dg_app` under RLS.

---

## 5. API design

- **Contract-first OpenAPI 3.1**, generated from FastAPI and checked into the repo (`openapi.json`). The iOS client is generated with `swift-openapi-generator`. CI fails on breaking changes (`oasdiff`).
- REST resources follow the contexts: `/accounts`, `/transactions`, `/budgets`, `/recurring`, `/goals`, `/holdings`, `/fixed-income`, `/properties`, `/liabilities`, `/networth`, `/forecast`, `/insights`, `/events`, `/tax/{year}/…`, `/documents`, `/connections`, `/chat` (SSE).
- **Sync for the app** (M0.7): `GET /v1/sync?since=<cursor>` returns changed rows per entity type plus deleted keys. Triggers append keys to an append-only `sync_change` log stamped with the writing transaction's `xid8`; a read takes changes below `pg_snapshot_xmin(pg_current_snapshot())`, so a transaction that commits late is never skipped (a plain sequence cursor would skip it). Full snapshots read the tables directly. The cursor carries an epoch (`sync_epoch` row + cluster `system_identifier`): after a restore the server answers `410` and the app resyncs; a restore in place must run `SELECT sync_rotate_epoch()`. The app keeps a GRDB cache for instant launch and offline reads (NFR-020, NFR-023).
- Every money field is serialized as `{"amount": "123.45", "currency": "CAD"}`: a decimal string, never a JSON number.
- Idempotency keys are honoured on all POSTs (`Idempotency-Key` header).

---

## 6. Deployment (Phases 0–4: personal, self-hosted)

```mermaid
flowchart LR
    subgraph Tailnet["Tailscale tailnet (private)"]
        PH["iPhone<br/>(Tailscale app)"] --- HOST
        OTHER["Other devices<br/>(optional)"] --- HOST
    end
    subgraph HOST["Host = your Mac (today) · dollarguru.&lt;tailnet&gt;.ts.net"]
        RT["Docker runtime<br/>(Linux VM, arm64)"]
        PROD["Compose project dollarguru-prod<br/>vault · api · worker · dispatcher · postgres · tailscale<br/>(agent, mcp later)"]
        DEV["Compose project dollarguru-dev<br/>(synthetic Rivera data)"]
        LD["launchd agents<br/>stack start · nightly backup · monthly restore drill"]
        KC["macOS Keychain<br/>vault identity"]
    end
    HOST -- "outbound only" --> Ext["Plaid · Anthropic · APNs · BoC Valet · IMAP"]
    HOST -. "restic, nightly (encrypted)" .-> DISK["Internal disk repo<br/>+ S3 ca-central-1 copy<br/>(+ optional drive)"]
```

**The host is a role, not a machine.** Everything that makes DollarGuru run is in three movable things:
1. the **Compose project** (`infra/compose.prod.yaml` plus a host profile `infra/hosts/<host>.env`)
2. **two data volumes**: `pgdata` (PostgreSQL) and `blobs` (encrypted documents and raw payloads)
3. the **age-encrypted secrets vault** plus its master key

Moving hosts means: back up, copy, restore, then point the stable Tailscale name at the new machine. The iPhone app always talks to `dollarguru.<tailnet>.ts.net`, so it never needs reconfiguring. Step by step: `docs/runbooks/host-migration.md`.

- **No public ingress.** No container publishes a host port. A Tailscale **sidecar container** joins the tailnet as its own node `dollarguru` (tag `tag:dollarguru`) and its Serve config terminates HTTPS with the `*.ts.net` certificate and proxies to `api:8000` (Funnel off). There is no Caddy (M0.6). macOS firewall on; nothing is bound to LAN or public interfaces. Plaid webhooks are not used; scheduled polling is enough.
- **Runtime on macOS:** Docker Desktop (decided in M0.6), started at login. All images are built **multi-arch (arm64 + amd64)** so the same tags run on a Mac or an x86 cloud VM. Containers use `restart: unless-stopped`.
- **Always on:** a `launchd` agent (`infra/hosts/macos/ca.dollarguru.stack.plist`) waits for Docker Desktop, unlocks the vault into a RAM-only volume and starts the stack at login. **FileVault disables automatic login**, so after an unplanned restart the stack waits for you to log in (the Healthchecks.io heartbeat alerts you); for planned restarts use `sudo fdesetup authrestart`. Correction (M0.6): earlier text recommended automatic login, which cannot be combined with FileVault.
- **Sleep tolerance:** Procrastinate only looks back 10 minutes for missed periodic runs, so the worker runs a **catch-up loop** that defers the latest missed slot of each periodic task once (idempotent per slot) after sleep or downtime, and records it as `ops_run(kind='catch_up')`. Overnight sleep only delays syncs and alerts. Plaid's sync cursor guarantees no transactions are lost.
- **Prod and dev side by side:** separate Compose project names, volumes, ports and secrets. `dev` never sees prod data or credentials. A heavy test run can be throttled with Docker CPU limits on the dev project.
- **Deploy:** on the host, `make prod-deploy` builds both images from a clean checkout (refusing uncommitted changes), takes a pre-deploy backup, migrates, waits for health and, on failure, downgrades the schema and restarts the previous images. CI builds and scans the same Dockerfile on every PR but publishes nothing: GitHub build attestations are unavailable for user-owned private repositories and Actions minutes are scarce (decided 2026-12-14). A profile may set `DG_IMAGE_SOURCE=registry` to pull attestation-checked GHCR images once CI publishes them again. CI on GitHub runs tests only and never touches prod or real data.
- **Backups (M0.6):** nightly at 03:30 and before every deploy, a `pg_dump` (as the `dg_backup` role, the only `BYPASSRLS` role) with a manifest from the same snapshot, the blob volume and the encrypted vault go to a **restic repository on the internal disk**, then `restic copy` to **S3 `ca-central-1`** once the bucket exists (restic encrypts first; the key can't delete). An external drive is an optional extra copy. Retention is 7 daily, 8 weekly and 12 monthly. The recovery kit (vault identity + restic password) lives in your password manager.
- **Monthly restore drill:** restore the latest snapshot (offsite when configured) into the isolated `dollarguru-drill` project (no egress, no worker), unlock the vault *from the backup*, then check schema head, per-table counts and audit heads against the manifest, every audit chain, the RLS catalogue, INV-01, reference data and a two-household isolation probe; record, alert on failure, tear down.
- **Monitoring:** Healthchecks.io (free; receives no financial data) gets a stack heartbeat from the worker every 5 minutes and pings from the backup and drill jobs; it emails and pushes (ntfy) when one is late or fails. The console health page (M0.8) and APNs pushes (M1.13) come later. Sentry stays optional.
- **AWS mode (ADR-023):** the same images can run on AWS `ca-central-1`, chosen by `DG_DEPLOY_MODE=aws`. The **personal profile** is one EC2 host running this Compose file with RDS PostgreSQL, S3 (SSE-KMS), a KMS-backed `KeyProvider`, Secrets Manager and SES receiving, still Tailscale-only. The **distribution profile** (ECS Fargate, Multi-AZ RDS, ALB + WAF) is what the *Distribution Gate* (ADR-020) requires. Architecture, switch steps and monthly costs for both modes: `10-deployment-modes.md`.

---

## 7. Cross-cutting

| Concern | Approach |
|---|---|
| Multi-tenancy | `household_id` on every row; Postgres RLS (`SET app.household_id`) on every session; a superuser bypass only for migrations. INV-07 tests. |
| Auth | Sign in with Apple → server session; passkeys for the web console; device-bound refresh tokens; Face ID gate in the app (ADR-018). |
| Encryption | Disk encryption on the host (FileVault on a Mac, LUKS or provider encryption on a VM); TLS everywhere (Tailscale Serve on the tailnet); per-file envelope encryption for documents and raw payloads (libsodium secretbox, data keys wrapped by a master key from the vault); provider tokens in the vault only. |
| Audit | `AuditLog` hash chain; every agent tool call and approval is logged. |
| Observability | Structured JSON logs (structlog) → local Loki + Grafana (or plain journald at first); job metrics from Procrastinate tables; Healthchecks.io (free tier) pings from scheduled jobs; Sentry (free developer tier) for API and iOS crash reports, with PII scrubbing. |
| Config | 12-factor env vars + `rulesets/` data in git; feature flags in a `feature_flag` table (per household). |
| Time | All timestamps `timestamptz` in UTC; display in `America/Toronto` (household setting); financial dates (`posted_on`, `maturity_on`) are `date` with no timezone. |
| i18n | `en-CA` first; all user-facing strings in String Catalogs (iOS) and gettext (server) from day one, so `fr-CA` can be added later (NFR for French). |

---

## 8. Phase-by-phase architecture growth

| Phase | Architecture added | Stays out |
|---|---|---|
| 0 Foundation | Repo, CI, self-hosted Mac host + Tailscale (portable host profiles), Postgres + RLS, core/money/provenance, outbox, audit, identity, seed taxonomy, rulesets structure, iOS shell with auth and the 5 tabs, web console shell | Connectors |
| 1 Core money | Connectivity framework + adapters (Plaid trial for Scotiabank/Tangerine/RBC/Sun Life, files and statements, IMAP bank alerts), projection pipeline, categorization, rules, transfers, budgets, recurring, basic net worth, detectors with templates, APNs, **MCP read-only server**, statement documents | LLM narration |
| 2 Wealth & planning | Holdings/prices/ACB, fixed-income engine, property and amortization engines, goals, cash-flow forecast, debt planner, contribution room, retirement (deterministic + Monte Carlo), reports | Tax filing |
| 3 Guru (AI agent) | Agent container, context card, tool layer, approvals, narration + faithfulness checks, scenario simulator, purchase advisor, memory with consent, evals harness | Autonomous actions |
| 4 Canadian tax | Tax context (CA plugin), slip templates, TaxItems, T1 estimate engine, filing pack, benefits and notices, document vault, email receipts, advisor grants | NETFILE certification (deferred to the Distribution Gate) |
| 5 US | `tax_us` plugin, US enums and rulesets, US slips, USD accounts at full parity, FinanceKit adapter (US Apple Card/Cash) | — |
| 6 Cross-border | `xborder` plugin: residency periods, FTC calculation, T1135/FBAR/8938 detection, coordinated packs, professional-review workflow | Treaty determinations without a professional |
