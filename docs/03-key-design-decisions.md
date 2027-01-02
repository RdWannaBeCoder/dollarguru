# 03 · Key Design Decisions (ADRs)

Each record gives the decision, why, what was rejected, and **when to revisit**. To change one, add a new ADR that supersedes it; don't edit history.

| ADR | Decision | Status |
|---|---|---|
| 001 | Modular monolith, one Python codebase, multiple processes | Accepted |
| 002 | Python 3.14 + FastAPI backend; Swift 6 + SwiftUI iOS; contract-first OpenAPI | Accepted |
| 003 | PostgreSQL is the only datastore (queue, cache, RLS tenancy); no Redis | Accepted |
| 004 | Money = integer minor units + currency; Decimal for rates; no floats | Accepted |
| 005 | Append-only facts with provenance; projections; outbox events (not full event sourcing) | Accepted |
| 006 | Provider-agnostic connector framework; personal-phase sources chosen for $0 cost | Accepted |
| 007 | Deterministic, versioned calculation engines; the LLM never does arithmetic | Accepted |
| 008 | Jurisdiction plugins; tax rules as versioned data + code per tax year | Accepted |
| 009 | Agent = one orchestrator (Guru) with typed tools on Claude; rules-first insights; approval gate; advice perimeter | Accepted |
| 010 | On-device OCR + template parsers + Claude vision fallback for documents | Accepted |
| 011 | One Canadian-region VM, Docker Compose, Tailscale-only access for Phases 0–4 | **Superseded by 021** |
| 012 | Envelope encryption; age-encrypted secrets vault; restic backups | Accepted |
| 013 | iOS: server-authoritative, GRDB read cache, no CloudKit | Accepted |
| 014 | Tax: build the estimate engine + filing pack; file via certified software; defer certification | Accepted |
| 015 | Ship a read-only MCP server in Phase 1 (pulled forward from Module 27) | Accepted |
| 016 | Build-over-buy rule and REA usage policy | Accepted |
| 017 | Notifications: APNs direct, a notification budget, quiet hours, weekly digest | Accepted |
| 018 | Auth: Sign in with Apple + passkeys; Face ID app lock | Accepted |
| 019 | Testing: property tests for engines, golden vectors for tax, evals for the agent | Accepted |
| 020 | Distribution Gate: the explicit checklist before anyone other than your household uses it | Accepted |
| 021 | Self-host on your Mac for Phases 0–4; host-portable packaging (Mac → Mac mini → cloud VM) | Accepted |
| 022 | Fast spend signals from Apple Wallet taps; bank-alert and receipt email configured per person (forwarding by default, own-mailbox IMAP optional); only the backend reads mail | Accepted |
| 023 | Two deployment modes, local Mac (default) and AWS `ca-central-1`, selected by config behind ports | Accepted |

---

## ADR-001 · Modular monolith

**Decision.** One Python package, `dollarguru`, with bounded-context sub-packages and five entry points (`api`, `agent`, `mcp`, `worker`, `scheduler`), deployed as separate containers from the same image.

**Why.** One developer working through Claude Code, one user, one VM. A monolith gives one test suite, one migration history, transactional consistency across contexts, and no network hops between them. Contexts are isolated by `import-linter` contracts, so splitting one out later is mechanical.

**Rejected.** Microservices (operational cost, distributed transactions over money data). Serverless functions (cold starts, harder local testing, vendor lock-in for the job model).

**Revisit when.** More than one team works on the code, or a context (likely `intelligence` or `connectivity`) needs independent scaling after distribution.

---

## ADR-002 · Languages and contract

**Decision.** Backend in **Python 3.14** (FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, uv). iOS in **Swift 6 / SwiftUI**, iOS 26 minimum. Python moved from 3.13 to 3.14 at M0.1 for the standard-library `uuid.uuid7()`. **The OpenAPI 3.1 spec is the contract.** The Swift client is generated with `swift-openapi-generator`. Web console: server-rendered Jinja + HTMX, with no SPA framework until the PRD's web platform is built.

**Why Python.** It has the strongest ecosystem for this workload: `decimal`, data and statistics libraries for recurring detection and Monte Carlo, OFX/QFX and PDF parsing, the Anthropic SDK and Claude Agent SDK, the MCP Python SDK, open-source Canadian tax references (`canatax`, `t4127-engine`) to validate against. Claude Code is highly productive in it.

**Why not share code with iOS (Swift on server / Vapor).** It would allow a shared domain model, but would lose the Python finance, LLM and connector ecosystem. The OpenAPI contract plus generated types covers most of what sharing would give.

**Revisit when.** The web app (PRD future platform) starts; then evaluate a SvelteKit or Next.js frontend that consumes the same OpenAPI.

---

## ADR-003 · PostgreSQL for everything

**Decision.** PostgreSQL (19 since December 2026; it was 17 at M0.3) is the system of record **and** the job queue (Procrastinate), the cache (materialized tables), the tenancy boundary (RLS) and, later, vector search (pgvector). No Redis, Kafka or separate search engine.

**Why.** Fewer moving parts and one backup. Transactional outbox and job enqueueing happen in the same transaction as the data change, which removes a whole class of "event lost" bugs.

**Revisit when.** Job throughput exceeds roughly 50 jobs/s sustained, or multi-region is needed.

---

## ADR-004 · Money representation

**Decision.**
- `Money(amount_minor: int, currency: str)`, an immutable value object. DB: `BIGINT` + `CHAR(3)`.
- Rates, FX and prices: `Decimal`, stored as `NUMERIC(p,s)` with a declared scale per field (FX `18,10`; unit prices `20,8`; interest rates `9,6`).
- Rounding happens only at defined boundaries, with a declared mode per engine (CRA convention: round tax to the cent, half-up). Intermediate values stay `Decimal` at full precision.
- Arithmetic between different currencies is a type error unless an `FxRate` (with its source and date) is passed explicitly.
- JSON: decimal strings.

**Why.** Exactness, auditability and simple equality checks (NFR-031). Integer minor units make INV-01 a precise integer comparison.

**Rejected.** Floats (rounding drift). `NUMERIC` for all amounts (fine, but easy to misuse in Python as float through ORMs).

---

## ADR-005 · Append-only facts, projections, outbox

**Decision.** Provider and import data lands in immutable `raw_record` rows. The ledger (`transaction`, `holding`, `balance_observation`) is a **projection** built by deterministic code. User and agent changes are versioned `transaction_annotation` rows. Domain events go through a transactional outbox to consumers (budgets, recurring, detectors, snapshots).

**Why.**
- Re-projection after a parser or categorizer fix is a job, not a data migration.
- It gives the edit history (FR-031, FR-441) and lets the agent's suggested categorizations show who made each change.
- Provenance and certainty labels are available on every figure (FR-288).

**Rejected.** Full event sourcing: too much ceremony for a solo build, and reporting queries become painful. Mutable rows without history fail the auditability requirement.

---

## ADR-006 · Connector framework and personal-phase sources

**Decision.** Every source implements one interface:

```python
class SourceAdapter(Protocol):
    kind: AdapterKind                       # plaid | questrade | wealthsimple | file | email | flinks | snaptrade | financekit ...
    capabilities: set[Capability]           # TXNS, BALANCES, HOLDINGS, ACTIVITIES, STATEMENTS, LIABILITY_DETAILS
    async def link(self, ctx, params) -> LinkResult            # interactive auth where needed
    async def fetch(self, ctx, conn, cursor) -> FetchResult    # raw items + next cursor (idempotent)
    async def health(self, ctx, conn) -> HealthStatus
    def project(self, raw: RawRecord) -> list[LedgerFact]      # pure mapping to normalized facts
```

The `Institution.routing` field lists the preferred adapters per institution, so changing the provider for an institution is a data change. Each adapter has a recorded-fixture test suite.

**As built (M1.1).** The protocol lives in `contexts/connectivity/domain/adapter.py`: `kind`, `version`, `capabilities`, `min_refresh`, `fetch(ctx, cursor)` (an async iterator of pages, each with raw items, the accounts seen and the cursor to resume after it), `repair(error)` (a `RepairAction`: retry, re-link, import fallback or contact the institution) and a pure `project(raw)`. `link` moves to M1.3 with Plaid Link, and `health` is computed from sync runs by the `connection_health` engine rather than asked of the adapter. Every adapter must pass the contract suite in `backend/tests/contract/adapters/` (resumable from every cursor, idempotent re-fetch, pure projection, no floats, no payload in logs). The only adapter in M1.1 is `fixture` (Rivera replay), registered only when `DG_ENV` is dev or test.

**As built (M1.3).** The `plaid` adapter wraps the official `plaid-python` SDK (decided by Rahul) behind `plaid/gateway.py`, which reads raw response bodies with `Decimal` rather than the SDK's float models. Products are Transactions, Investments and Liabilities only (never Auth or any money-movement product; INV-10 bans those SDK packages). Linking is a server-tracked `link_session`: the API creates it and seals the app's `public_token` to the worker's intake key; only the worker holds the Plaid secret, exchanges the token and stores the access token. There are no webhooks (no public ingress): the worker schedules follow-up syncs after a link or a manual sync. At the Trial cap DollarGuru warns but does not block; Plaid's `TRIAL_CONNECTION_LIMIT` ends the link as `item_limit` with statement import offered. A person cannot link the same bank twice (use Repair). `GET /v1/connections/{id}/alternatives` lists alternative routes from `Institution.routing`.

**Personal phase sources (Phases 0–4), ordered by preference:**

| Data | Source | Cost | Notes |
|---|---|---|---|
| Big-bank chequing, savings, cards, LOC | **Plaid Trial plan** | $0 | New US/Canada Plaid teams created on or after Apr 15, 2026 get real production data free, capped at 10 Production Items (one Item = one institution login). Enough for one household. **Your institutions:** Scotiabank (banking, TFSA, mortgage, GIC, RESP), Tangerine (separate login), RBC (banking, TFSA, mortgage, GIC, RESP) and Sun Life (group RRSP, to confirm on Plaid). That is about 5 Items for the two adults together (joint accounts share logins), leaving room for US banks in Phase 5. RBC has a history of Plaid breakage, so its file fallback is built first-class. |
| Bank-held TFSA/RESP/GIC holdings (Scotiabank, RBC, Tangerine) | Plaid investments where returned + **statement parsers** | $0 | Bank investment accounts usually hold mutual funds and GICs; unit prices come from the provider holding or the statement. GIC terms (rate, compounding, maturity) always come from the confirmation or statement (M2.3). |
| Sun Life group RRSP | Plaid (if the listing works) → otherwise **my Sun Life export + statement parsing** | $0 | Detailed transactions are online-only at my Sun Life; REA-1 maps the own-account export flow. RRSP contribution receipts come from my Sun Life documents. Employer match into a DPSP is tracked as a separate account. |
| Questrade / Wealthsimple (not used by your household) | Deferred adapters | — | Designed (Questrade official API; Wealthsimple own-account client) but not built until another user needs them (Distribution Gate). |
| Any account without a connection | **File import**: CSV, OFX/QFX, PDF statements | $0 | Parsers per institution, built from your own statement samples. Claude vision handles unknown PDF layouts. |
| Near-real-time spend signal | **Apple Wallet taps** via the Shortcuts *Transaction* automation and a DollarGuru App Intent; optionally **bank alert emails** through per-person email routes (ADR-022) | $0 | Parsed into `email_alert` raw records and reconciled with the provider or statement later. |
| GICs | Manual entry + statement/confirmation PDF parsing | $0 | No aggregator reliably exposes GIC terms (research gap). |
| Property values | Manual, with valuation date and method | $0 | Comparable-sales sites are used by you, not scraped. |
| FX | **Bank of Canada Valet API** | $0 | Free and keyless; cache daily rates. |
| Prices (funds without quotes) | Statement prices / manual | $0 | |
| Credit score | Manual import (e.g. a screenshot or PDF from a free score provider) | $0 | |

**Commercial swap at the Distribution Gate.** Add `flinks` (Canadian banks), `snaptrade` (brokerages), a paid Plaid plan, and an accredited open-banking provider when Canada's framework goes live. The domain model does not change.

**Revisit when.** Plaid's Trial terms change, you exceed 10 Items, or Canadian open banking access opens for accredited providers.

---

## ADR-007 · Deterministic engines; no LLM arithmetic

**Decision.** All financial calculations live in `engines/` as pure, versioned functions: budget, forecast, fixed income, amortization (Canadian semi-annual compounding), ACB, rental, net worth, retirement, debt, contribution room, and the tax engines. Each result records `engine_version` and `inputs_hash`. The agent gets numbers only from tool results. A post-check fails any answer that contains a number not present in the tool results or facts (INV-05), apart from whitelisted trivial forms such as years and counts.

**Why.** PRD principles: "Explainable and auditable financial calculations"; NFR-030; risk register ("Incorrect AI recommendations").

---

## ADR-008 · Jurisdiction plugins and versioned rules

**Decision.**
- `tax/jurisdictions/{ca,us,xborder}` implement a `Jurisdiction` protocol: `slip_types()`, `registered_plans()`, `estimate(profile, ruleset)`, `detectors()`, `deadlines(year)`, `filing_pack(estimate)`.
- Rule data (brackets, credit amounts, contribution limits, CPP/EI/OAS parameters, deadlines) lives in `rulesets/<jur>/<year>/*.yaml`, with a `source` citation per value (CRA page and date retrieved). It is loaded into `RuleSetVersion` with a content hash.
- Provinces are sub-plugins (`ca/provinces/on.py`, …). **Quebec (TP-1)** is a separate later plugin. At launch, Quebec residents get estimates flagged "federal only" plus a referral note (PRD v2 Quebec gap).
- New tax year = new ruleset folder + golden tests. Engine code changes only when the form logic changes.

**Why.** Annual rule churn becomes reviewable data diffs, and US/cross-border support adds plugins without touching core tables (PRD §4 architecture requirement).

---

## ADR-009 · AI agent architecture

**Decision.**
1. **One orchestrator** (Guru) with a typed tool layer, not a society of agents. The PRD's specialized workflows (Cash Flow, Budget, Investment, GIC, Property, Tax, Retirement, Purchase, Household) are implemented as **tool groups plus workflow prompts** that Guru selects. This follows the PRD's note that multiple independent LLMs are not required.
2. **Models (Anthropic API):** `claude-sonnet-5-5` for conversation and planning; `claude-haiku-5-5` for high-volume categorization suggestions, extraction cleanup and insight narration; `claude-opus-5-5` reserved for offline jobs such as the annual tax-review pass and eval grading. Model IDs are config.
3. **Insights are rules-first.** Detectors decide *whether* something matters and compute the numbers. The LLM only writes the explanation and helps rank, so the product still works if the LLM is down.
4. **Approval gate.** Tools are split into `read` (default) and `propose`. Proposals create `ApprovalRequest`s. Nothing changes until you approve. There are no tools for money movement, trading or contacting third parties (PRD §10).
5. **Advice perimeter.** Each answer is classified as education, general guidance, personalized cash-flow and registered-account mechanics (in scope), or security-specific investment recommendations (out of perimeter: the agent explains the trade-offs and does not name specific securities to buy or sell). This follows CSA Staff Notice 11-348 context and keeps the product distributable later without registration. While the only user is you, the perimeter is still enforced so the behaviour you validate is the behaviour you would ship.
6. **Context card.** A compact household summary (≈2–4k tokens, regenerated on change) is cached with Anthropic prompt caching. Detail always comes from tools.
7. **Memory** = explicit `MemoryItem`s created only with consent and shown in Settings; no hidden long-term memory.

Details in `05-ai-agent-design.md`.

---

## ADR-010 · Documents and OCR

**Decision.** Capture and first-pass OCR on the device (VisionKit document camera + Vision text recognition, plus the structured document recognition API on iOS 26 where available). Server-side, use template parsers for high-volume known layouts (your banks' statements, CRA slips, NOA) and **Claude vision with a JSON schema** for everything else. Fields carry confidence, and low confidence goes to review.

**Why build.** On-device OCR is free and private. Template parsers for a household's dozen document layouts are cheap to write with Claude Code. Per-page OCR vendors (about $0.01–$0.08 per page from the research) are unnecessary at personal volume.

**Revisit when.** Thousands of users with diverse documents. Then benchmark a commercial receipt API against Claude vision on cost and accuracy.

**As built for statements (M1.2, `docs/specs/M1.2.md` §13).** Template parsers read the PDF text layer with word positions (RBC chequing, rebuilt from the layout of real statements; RBC credit card still provisional). CSV, OFX/QFX and QIF go through built-in profiles or a saved column mapping. A PDF no template knows goes to Claude Opus 5.5 only with the person's consent for that one file, with a JSON schema, a US$5 monthly household cap, and every row reviewed before commit (rows are stored as `estimated`). Parsing runs in a resource-limited child process with no network.

---

## ADR-011 · Hosting for Phases 0–4 (superseded by ADR-021)

> Superseded Dec 12, 2026: the household chose to self-host on its Mac. Kept for history; the cloud VM remains the documented alternative target.

**Decision.** One Linux VM in a **Canadian region** (**Toronto**, as decided; for example DigitalOcean TOR1 or AWS Lightsail `ca-central-1`), 2 vCPU / 4 GB RAM / 80 GB disk, Docker Compose, **Tailscale-only access**, OpenTofu for the VM, DNS and backup bucket. Verify current pricing at setup; this class of VM is typically in the low tens of dollars per month.

**Why.**
- Canadian data residency from day one (useful for Quebec Law 25 and PIPEDA expectations later).
- Smallest attack surface: there is no public endpoint.
- Lowest cost; the same images move to managed AWS `ca-central-1` at the Distribution Gate.

**Rejected.**
- Running on your Mac: the agent must monitor 24/7.
- Fully managed PaaS now: more cost and lock-in, with no benefit for one user.
- Supabase or Firebase: RLS-heavy designs are possible there, but the job queue, encryption and agent process still need a server.

---

## ADR-012 · Secrets, encryption, backups

**Decision.**
- Secrets (Plaid access tokens, my Sun Life session material if an export helper is used, the Anthropic key, the APNs key) live in an **age-encrypted vault file**. On a Mac host the age identity is stored in the **macOS Keychain**; on a Linux host it is a TPM2-sealed systemd credential. Host scripts pipe it (stdin only) into the `vault` container, which decrypts the vault into a **RAM-only tmpfs volume**, one read-only folder per service listing only that service's entries (`infra/secrets-manifest.yaml`). Inside containers the `SecretStore` adapter is always `files`; "Keychain" and "TPM" describe where the host keeps the identity, not separate adapters (corrected in M0.6). AWS Secrets Manager is the adapter in AWS mode.
- Raw payloads, provider credentials and documents are encrypted with **per-household data keys** wrapped by the vault's `kek_v1` (decided in M1.1, spec Q2; replaces the original per-object libsodium secretbox). The cipher is ChaCha20-Poly1305 from `cryptography`, with associated data that binds each ciphertext to its table, household and row, so a ciphertext copied to another row fails to open. `payload_hash` is an HMAC-SHA256 under a key derived (HKDF) from the household's first payload key, never the encryption key itself. Provider tokens live in the `connection_credential` table, reachable only by the `dg_cred` role, because the vault is read-only at runtime (spec Q3). Only the worker loads the KEK. Re-wrapping data keys under a new KEK is deferred to M0.9 (docs/07). Plaid's `client_id` and `secret` (M1.3) are vault entries mounted for the worker only; the API learns whether Plaid is usable from `provider_quota.worker_ready_at`.
- Backups (M0.6, decided by Rahul): restic (encrypted client-side) to a repository on the host's internal disk nightly and before each deploy, then `restic copy` to S3 `ca-central-1` (versioned bucket, an access key that cannot delete data) once the bucket exists; external drives are optional extra copies. A dedicated `dg_backup` role (the only `BYPASSRLS` role, read-only sessions) takes the dump. The recovery kit is the vault identity plus the restic password. Monthly automated restore drills (ADR-021).

---

## ADR-013 · iOS data strategy

**Decision.**
- The server is authoritative. The app keeps a **GRDB (SQLite)** read cache filled by `/sync` cursors, which gives instant launch, offline read, and widgets that read the shared app-group database.
- Writes go to the API, optimistically applied locally and rolled back on error.
- No CloudKit or SwiftData sync, to avoid split-brain financial data.
- Face ID lock; screenshots blurred in the app switcher.

---

## ADR-014 · Tax: estimate + filing pack, file via certified software

**Decision.**
- Build the Canadian T1 **estimate** engine (federal + provinces except Quebec at first), TaxItems discovery, and a **FilingPack**: a line-by-line worksheet and slip summary.
- During personal use you **file through NETFILE-certified consumer software** (several are free or pay-what-you-want and support Auto-fill my return), using the pack to check every line.
- The engine is validated against CRA worked examples, the open-source `canatax` and `t4127-engine` packages (used only as test oracles; note that `t4127-engine` is AGPL, so it is not linked into distributed code), and your own past returns (golden vectors).
- **Deferred to the Distribution Gate:** CRA NETFILE certification (annual, product-level) vs embedding a certified partner (the research found CloudTax offers an API, with no Quebec support).

**Why.** Certification is impossible to justify for one user. The estimate engine and year-round TaxItems are the differentiating part (PRD Module 12). Filing itself is a commodity.

---

## ADR-015 · MCP server in Phase 1

**Decision.** Ship a **read-only MCP server** in Phase 1 (PRD Module 27 was "Could", Phase 5) exposing the same application services: `get_accounts`, `search_transactions`, `get_budget_status`, `get_cashflow_forecast`, `list_upcoming_events`, `get_networth`, `list_insights`, `explain_insight`, and more as contexts land. Transport: streamable HTTP inside the tailnet, plus a stdio shim for Claude Desktop and Claude Code.

**Why.**
- You can interrogate your real data with Claude **before** the in-app agent exists (Phase 3), which is the fastest way to learn which questions and insights matter.
- The MCP tools are the same tool layer the Phase 3 agent uses, so they are built once and tested early.

**Guardrails.** Household-scoped token; read-only; every call is audit-logged; the `ai_access` consent check applies.

---

## ADR-016 · Build-over-buy and REA policy

**Rule.** Build when the 24-month total cost of building (your time via Claude Code, compute, upkeep) is lower than buying **and** building does not create compliance exposure you cannot carry. During personal use, buy only:
- the Apple Developer Program (TestFlight, APNs; required)
- Anthropic API usage
- nothing for hosting during the personal phase (self-hosted on your Mac, ADR-021); external backup drives are a one-time purchase
- a domain name (optional; only if you want a public name)

Everything else is built or uses free tiers and official free APIs (Plaid Trial, BoC Valet).

**REA (Reverse Engineer Anything, `morluto/rea`).** Use REA to understand how existing software behaves so we can implement our own version. It is never used to copy proprietary code or assets, or to bypass security. Allowed targets:
1. Your own accounts' web apps and network traffic, to keep own-account read paths working (my Sun Life export; RBC/Scotiabank/Tangerine statement export flows).
2. Observable behaviour of competitor features on the web (e.g. how a recurring-detection UI treats variable amounts, how rules interact), producing a **behaviour spec**, not code.
3. File formats you legitimately possess (exported statements, tax-software export files) to build importers and exporters.

Every REA investigation produces `docs/re/<target>.md` with findings labelled **seen / inferred / unknown**, the legal basis (own account, interoperability), and the clean-room spec Claude Code then implements. Full playbook: `08-reverse-engineering-playbook.md`.

---

## ADR-017 · Notifications

**Decision.**
- APNs called directly from the worker (token-based `.p8` auth), with no Firebase.
- Every push maps to an `Insight` or `FinancialEvent`.
- A per-user **notification budget** (default: at most 3 pushes/day, unlimited for `urgent`), quiet hours (default 21:00–08:00), dedupe keys, and a Sunday weekly digest.
- Thresholds are user-configurable (risk register: intrusive notifications).

---

## ADR-018 · Authentication

**Decision.**
- Sign in with Apple on iOS (server verifies the identity token) issues a server session plus a device-bound refresh token, stored in the Keychain.
- Passkeys (WebAuthn) for the web console.
- MFA is implied by device and passkey; Face ID gate on app launch and before showing account numbers.
- Household invites by single-use typed code, confirmed by the owner who compares a 6-digit number with the invited person (M1.12). Not a link: a universal link needs a file on a public web server, which a tailnet-only host doesn't have, and another app can claim a custom link.
- Inviting, letting in, removing, changing a role and deleting a household need a sign-in or passkey check in the last 5 minutes in the console; the app asks for Face ID.
- Advisor grants (Phase 4) are separate, scoped and expiring.

---

## ADR-019 · Quality strategy

**Decision.**
- **Engines:** unit tests plus Hypothesis property tests for every invariant in the domain model (INV-01…10).
- **Tax:** golden vectors per year (CRA examples, your previous returns, oracle comparisons), with a 100% pass gate before a ruleset version is activated.
- **Adapters:** recorded fixtures (VCR-style, scrubbed), plus a nightly live smoke test against your own connections.
- **Agent:** an eval set of more than 150 questions with expected tool calls and facts, faithfulness and perimeter graders, regression gated in CI for prompt and model changes.
- **iOS:** snapshot tests per screen against the PRD mockups, plus UI tests for critical flows.

Details in `09-testing-and-quality.md`.

---

## ADR-020 · Distribution Gate

Before anyone outside your household uses DollarGuru, all of these must be true:
1. Trademark clearance (CIPO/USPTO) for "DollarGuru"; App Store name reserved.
2. Move to managed infrastructure (`ca-central-1`): RDS, KMS, WAF, public ingress; pen test.
3. Commercial connectivity contracts (Flinks/SnapTrade/Plaid paid) or an accredited open-banking path; any own-account export helpers are removed from distributed builds unless an authorized path exists.
4. Privacy program: PIPEDA/Law 25 assessment, privacy policy, data-retention jobs live, breach-response runbook; SOC 2 readiness if selling to partners.
5. Advice perimeter reviewed by counsel (CSA/CIRO, provincial planner title rules).
6. Tax filing path chosen (certification vs partner) and Quebec plan.
7. Business model decided (subscription; no data selling, per NFR-014).
8. Sign in with Apple server-to-server notifications endpoint live (email relay changes, consent revoked, account deleted), now that public ingress exists (deferred from M0.4).
9. Shared rate limiter for sign-in, refresh and challenge routes (Postgres or Redis) once more than one API process serves traffic; M0.4 limits per process in memory (deferred from M0.4). M0.6 enforces one API process at startup (`WEB_CONCURRENCY` must be 1) until this exists.
10. Registry images for hosts that cannot build (e.g. AWS mode): CI publishing with keyless signing (cosign/Sigstore) or GitHub attestations (needs an organization or public repo). Since 2026-12-14 every host builds its own images from a clean checkout and CI only builds and scans (deferred from M0.6).
11. Point-in-time recovery: WAL archiving or RDS PITR, replacing nightly + pre-deploy dumps as the recovery point (deferred from M0.6; RDS provides it in AWS mode).

---

## ADR-021 · Self-host on your Mac; host-portable packaging

**Context.** The household's Mac is always on (it sleeps only overnight, by choice), and the owner prefers not to keep personal financial data with a cloud provider during the personal phase. A cloud VM would cost about US$12–24/month for two users.

**Decision.**
1. **Production runs on your Mac** for Phases 0–4: Docker Compose project `dollarguru-prod` on a macOS Docker runtime, started by `launchd`, reachable only over Tailscale at a stable name (`dollarguru.<tailnet>.ts.net`).
2. **Host portability is a requirement, not a hope.** The stack must lift and shift to (a) another Mac, (b) a Mac mini at home, or (c) a Linux cloud VM, with **no code changes and no iOS app changes**:
    - Multi-arch images (arm64 + amd64); no macOS-only dependencies inside containers.
    - All state lives in two named volumes (`pgdata`, `blobs`) plus the secrets vault; nothing is written to host paths outside `DG_DATA_DIR`.
    - Host differences are isolated in `infra/hosts/<host>.env` and `infra/hosts/<os>/` (launchd plists for macOS, systemd units for Linux). Same `make` targets everywhere: `prod-deploy`, `backup`, `restore`, `drill`, `migrate-host`.
    - Clients address the Tailscale name, never an IP or a machine name. Moving hosts transfers the name.
    - `SecretStore` backends: `keychain` (macOS), `age-tmpfs` (Linux), `kms` (cloud, later).
    - A **migration drill** (restore onto a second machine or a throwaway VM) is part of the M0.6 exit test, so portability is proven, not assumed.
3. **Sleep tolerance:** periodic jobs catch up after sleep (`last_run_at` + run-missed-once). Overnight sleep is acceptable because DollarGuru's alerts work on a scale of hours to days.
4. **Backups stay local by default** (encrypted external drives, one rotated offsite). Cloud backup is opt-in.

**Consequences.**
- Hosting cost is $0. Data stays on hardware you own, in Ontario.
- Availability is bounded by the Mac: travel with the laptop, OS updates and power cuts pause monitoring. The scheduler catches up afterwards.
- Your daily-use machine also hosts prod. This is mitigated by FileVault, the firewall, no LAN/public binding, separate prod/dev projects, the Keychain-held master key, and screen lock.
- Data still leaves the Mac for the services that do the work: Plaid (bank data), Anthropic (minimized AI context; no documents in chat) and Apple Push (alert text, set to "private" on the lock screen). These are listed in `06-security-and-privacy.md`.

**Revisit when.**
- The Mac stops being always-on, or the laptop travels often → move to a Mac mini (same runbook).
- More than your household uses it → the Distribution Gate (cloud, ADR-020).

---

## ADR-022 · Fast spend signals and per-person email

**Context.** Earlier versions assumed one dedicated mailbox for the whole install, polled over IMAP. That cannot tell which person an alert belongs to, does not fit two adults with different email accounts, and misses PRD FR-380 (a private forwarding address per user).

**Decision.**
0. **Apple Wallet taps are the primary fast spend signal.** DollarGuru ships an App Intent, *Log card purchase*, and each person adds the Shortcuts *Transaction* automation for their Wallet cards. Taps become `RawRecord(kind=wallet_tap)` and are reconciled against Plaid or statements, never trusted as the record. Reading the banks' own push notifications was considered and is impossible on iOS (no app can read another app's notifications). FinanceKit does not cover Canadian bank cards today.
1. Bank alert emails are **optional**, for what Wallet can't see (physical-card and online purchases, e-Transfers). Email input is configured **per person** as one or more `EmailRoute`s (domain model §9), created in the app with that person's `email_ingest` consent.
2. **Forwarding route (default).** Each route has a random, rotatable token. The person forwards bank alerts and receipts from their own mail provider to a private address carrying that token. In local mode the address is a plus-address on one household-owned mailbox, polled over IMAP and routed by token. In AWS mode it is `<token>@in.<your-domain>` on SES email receiving (ADR-023).
3. **IMAP route (optional).** A person may instead connect their own mailbox. The login is stored only through `SecretStore`, and the worker reads one chosen folder or label, allowlisted senders only. Gmail uses an app password in the personal phase. Outlook.com needs OAuth, and distributing a Gmail-reading app needs Google's restricted-scope verification, so both wait for the Distribution Gate.
4. **Devices never read email.** The iPhone only shows the route, its setup steps, verification codes and a test button. iOS background limits, credentials on several devices and duplicate ingestion rule out device-side polling.
5. Every `EmailIngest` carries `person_id` and `email_route_id`. `(email_route_id, message_id)` is unique.

**Rejected.** One shared mailbox (no attribution, misses FR-380). Per-device IMAP (unreliable on iOS, spreads credentials, duplicates). IMAP-only (needs a login to each person's whole inbox, and OAuth work per provider).

**Revisit when.** FinanceKit (or another Apple API) covers Canadian bank cards, a provider offers a scoped, read-only alert feed, or the Distribution Gate brings OAuth verification for Gmail and Outlook.

---

## ADR-023 · Two deployment modes: local Mac and AWS

**Context.** ADR-021 self-hosts on the Mac and keeps a Linux VM as a lift-and-shift target. Several later needs map naturally to AWS services (S3 for documents, KMS for key wrapping, SES for inbound mail, RDS for managed Postgres), and ADR-020 already names AWS `ca-central-1` for distribution.

**Decision.**
1. Two first-class modes, selected by `DG_DEPLOY_MODE=local|aws` in the host profile. **Local Mac stays the default** for Phases 0–4.
2. Mode differences live only behind ports: `SecretStore`, `KeyProvider`, `BlobStore`, `InboundMail` and `BackupTarget`. Each has a local and an AWS adapter with a shared contract test. Business code never checks the mode.
3. AWS has two profiles in OpenTofu: **personal** (one EC2 `t4g.small` running the same Compose file, RDS Single-AZ, S3, KMS, Secrets Manager, SES receiving, Tailscale-only access) and **distribution** (ECS Fargate, Multi-AZ RDS, ALB + WAF, NAT, public HTTPS).
4. Switching modes uses the host-migration backup-and-restore path plus a key re-wrap (vault master key ↔ KMS). The iPhone app is unchanged because the Tailscale name moves with the host.

**Cost (Dec 2026 list prices, `ca-central-1`, US$ before HST; details in `10-deployment-modes.md`).** Local Mac about US$10–20/month all-in. AWS personal about US$53–61. AWS distribution about US$257–265 before commercial aggregators.

**Consequences.** The AWS adapters are built in an optional milestone (M0.9) and only run in production if you choose AWS. Choosing AWS stores financial data with AWS in Canada, which reverses ADR-021's preference, so it is the owner's call.

**Revisit when.** The Mac stops being a reliable host, a second household joins, or AWS prices change enough to alter the comparison.
