# 07 · Phase Plan: design everything, build phase by phase

**Rollout scope now:** Phases 0–4 (personal use in your household). Phases 5–6 are designed (hooks exist in the domain model and architecture) but not built.
**Who builds:** Claude Code, working from this pack and the PRD v2.2 (`docs/prd/DollarGuru PRD v2.2.pdf`).
**How progress is judged:** every phase ends with an **exit test you run on your own money**. A phase counts as done when it is useful in your own life, not just when its features exist.

---

## 0. Operating model with Claude Code

1. **One milestone = one branch = one PR.** Each milestone below is sized for roughly 1–3 Claude Code sessions.
2. Before coding a milestone, Claude Code writes `docs/specs/M<id>.md`. This is a short spec listing the FR IDs covered, the API changes, the migrations, the tests, and any open questions. You review it, then Claude Code implements it.
3. **Definition of done (every milestone):**
    - tests green: unit, property, integration
    - `openapi.json` regenerated, with no unintended breaking diff
    - migrations reversible
    - the iOS screen matches the PRD mockup, verified by a snapshot test
    - docs updated
    - `CHANGELOG.md` entry
4. **Engines first, then services, then API, then iOS.** Engines are pure functions and the cheapest place to get correctness right.
5. **Seed data:** the synthetic *Rivera household* from the PRD screens (Ottawa, CAD, Northbank GIC maturing Jan 15, 2027 for $26,025) is the dev and test fixture throughout. Real data exists only in prod.
6. **REA tasks** (`08-reverse-engineering-playbook.md`) are separate milestones that produce `docs/re/*.md` behaviour specs before the implementation milestone that uses them.

---

## Phase 0 — Foundation

**Goal:** a deployable skeleton that has every hard decision built in: money, provenance, tenancy, audit, outbox, jurisdictions and auth.

| ID | Milestone | Key outputs | PRD refs |
|---|---|---|---|
| M0.1 | Repo & tooling | Monorepo layout, `uv` workspace, Ruff/Pyright/pytest/Hypothesis, import-linter contracts (layering + INV-10 "no money movement"), pre-commit, GitHub Actions (lint, type, test) | NFR-030 |
| M0.2 | Core primitives | `Money`, `Decimal` helpers, `FxRate` conversion, rounding policies, provenance mixin, ID types, clock abstraction; property tests | NFR-031, ADR-004 |
| M0.3 | Database baseline | Postgres in Compose, Alembic, `schema/001_core.sql` as the first migration, RLS policies + session-variable middleware, audit hash chain, outbox table + dispatcher | NFR-004–006, ADR-003/005 |
| M0.4 | Identity & household | SIWA verification, sessions, device refresh tokens, Household/Person/Membership/Consent, single-owner flow, passkey login for the console | NFR-002/003, FR-080 (partial) |
| M0.5 | Platform data | Currency table, BoC Valet FX job, Institution seed with routing for **Scotiabank, Tangerine, RBC, Sun Life** (plus the major Canadian banks for later), Category taxonomy seed (incl. CRA T776 expense set), Merchant seed, `rulesets/ca/2026/` skeleton with TFSA/RRSP/FHSA limits and key deadlines (each cited). Schedule the `worker purge-auth` job from M0.4 on Procrastinate (done: `identity:purge_auth`, hourly) | FR-010, FR-020 |
| M0.6 | Host & ops (self-hosted, portable) | **Built (spec `docs/specs/M0.6.md`).** images built on the host from a clean checkout (CI builds and scans only, since 2026-12-14); Compose `dollarguru-prod` (vault holder, postgres, migrate, api, worker, dispatcher, Tailscale sidecar node, ops) and `dollarguru-drill`; age vault unlocked into a RAM-only volume (identity in Keychain / TPM credential), `SecretStore=files`; `dg_backup` role and `ops_run`; restic to the internal disk + S3 `ca-central-1` copy (optional drives); `make prod-deploy` with pre-deploy backup and automatic rollback; monthly drill; worker catch-up after sleep and Healthchecks.io heartbeats; launchd agents and systemd units; runbooks (first deploy, recovery kit, backup and restore, offsite S3, host migration) | ADR-012/021 |
| M0.7 | iOS shell | Xcode project, DGKit packages, design tokens from the PRD screens, 5-tab navigation (Home, Money, Wealth, Goals, Guru), SIWA sign-in, Face ID gate, generated OpenAPI client, GRDB cache + `/sync`, TestFlight build; follow-up: generate the console CSS variables from the shared tokens (deferred from M0.8) | §6 navigation |
| M0.8 | Web console shell | **Built (spec `docs/specs/M0.8.md`).** HTMX console behind passkeys (sign-in and passkey flows from M0.4): health page (incl. M0.6 `ops_run`: last backup, copy, drill, deploy, catch-up), jobs page (with Retry/Cancel), audit viewer, manual data-entry forms (generic); operator (staff) role for the ops pages, deferred from M0.4. Deferred from M0.8: Playwright browser tests with a virtual WebAuthn authenticator and golden screenshots (CI job `console-e2e`, next console change); console CSS generated from M0.7's shared design tokens (M0.7 follow-up); manual account, balance and transaction forms on the M0.8 form layer (built in M1.2); console LLM-spend view (M3.1) | — |
| M0.9 | AWS mode (optional; ADR-023) | AWS adapters behind the existing ports (`SecretStore=aws`, KMS `KeyProvider`, S3 `BlobStore`, SES `InboundMail`, S3 `BackupTarget`) with contract tests on LocalStack; OpenTofu `aws-personal` profile; `make tofu-apply / rewrap-keys / secrets-push`; switch rehearsal with Rivera data in a throwaway account. Build only when you decide to run on AWS From M0.6: the offsite backup bucket + IAM user as OpenTofu (today `docs/runbooks/backup-offsite-s3.md`); decide point-in-time recovery (WAL archiving) here or when a second household joins. From M1.1: re-wrap every household `data_key` under a new KEK version (`kek_v2`), then retire `kek_v1`. From M1.3: Plaid webhooks (`trigger=webhook`, verified JWT) once there is a public endpoint. | ADR-020/023 |

**Exit test:** you sign in on your iPhone over Tailscale, see an empty household with today's USD/CAD rate, the drill job has restored a backup successfully, and a **migration rehearsal** works: the latest backup restored onto a second machine (another Mac or a throwaway Linux VM) passes the same checks.

---

## Phase 1 — Core financial management

**Goal:** all your day-to-day accounts flow in automatically (or through a fallback), are categorized, budgeted and watched, and you can question your data with Claude through MCP.

**Build order** (Rahul, 2027-01-01). M1.1, M1.2, M1.3, M1.8 and the backend of M1.4 are merged. M1.4's iPhone part is being finished alongside M1.9. Then:

M1.9 → M1.12 → M1.14 → M1.10 → M1.11 → M1.13 → M1.15 → M1.7 → M1.16 → M1.5 → M1.6

- The IDs stay as they are; only the order changes. It replaces any earlier order mentioned in the rows below.
- M1.9 comes before M1.11, M1.12 and M1.13: `docs/specs/M1.9.md` §4 lists what budgets can't rely on yet.

| ID | Milestone | Key outputs | PRD refs |
|---|---|---|---|
| M1.1 | Connectivity framework | **Built (spec `docs/specs/M1.1.md`, as built §13): PR A backend + console (#30), PR B iOS (#31).** `SourceAdapter` protocol, Connection/SyncRun/RawRecord, idempotent ingest, projection pipeline, dedupe, pending→posted, sync scheduling, Connection Health Center (API + console + iOS) From M0.6: `KeyProvider` (wrap/unwrap data keys with the vault's `kek_v1`) and `BlobStore` over the `blobs` volume, both already created and backed up. From M0.7: add `txn`/`balance_observation` to `/v1/sync` (trigger registry) and the `sync_change` compaction job with its narrow role. | FR-001–010, Module 16 (FR-320–326), NFR-033/034 |
| M1.2 | File import adapter | **Built (spec `docs/specs/M1.2.md`, as built §13): PR A backend + console (#38), PR B iOS import flow, imports list, manual balance update.** CSV/OFX profiles and PDF statement parsers for **RBC (first, as the Plaid fallback), Scotiabank, Tangerine and Sun Life**, built from your exports, OFX/QFX via ofxtools, PDF statement parsers (your banks), unknown-PDF → Claude vision extraction with review queue; manual account, balance and transaction entry forms in the console on the M0.8 form layer (deferred from M0.8) From M1.1: the import-fallback screen behind "Import a statement instead"; a stack e2e step that runs one fixture sync through the real worker container. Deferred from M1.2: rebuild the still-provisional RBC credit-card PDF template and RBC/Tangerine CSV profiles from `tools/import_sniff.py` layouts of real files (any time a sample arrives); a console form to correct a manual transaction (the API has `POST /v1/transactions/{id}/correct`; the console only removes). | FR-005/006, FR-253 |
| M1.3 | Plaid adapter | **Built (spec `docs/specs/M1.3.md`, as built §13): PR A backend + console (#41), PR B iOS (LinkKit, Connect a bank, Repair, alternatives, Disconnect).** Plaid Link in iOS, Trial-plan production team; connect Scotiabank, Tangerine (separate Item), RBC and try Sun Life; `/transactions/sync` cursors, balances, liabilities (mortgages), investments (bank TFSA/RESP, Sun Life RRSP where returned), webhook optional; Item budget tracker (Trial cap 10) From M1.1: Plaid Link, update-mode re-link (`RepairKind.relink`), webhooks (`trigger=webhook`); alternative routes in connection detail (FR-323). From M1.2: the stack e2e step (deferred from M1.1) that runs one fixture sync and one CSV import through the real worker container; the daily `documents:purge_deleted_blobs` job (sealed blobs of deleted documents, intake files of discarded or failed uploads older than a day; built as `connectivity:purge_files`). Deferred from M1.3: Plaid webhooks (need public ingress: M0.9); Plaid institution ids in refdata `provider_ids` (add as you link each bank, runbook `plaid.md`). | FR-001–004 |
| M1.4 | Bank investment accounts | **Built, spec `docs/specs/M1.4.md`.** Part 1 (§14): backend and console. Part 2 (§15): the iOS screens (type and plan on the account page, the "we don't recognise this account type" card, activity, holdings and GIC terms in the import preview). Open: withdrawals from Tangerine funds (§16), once the data has one; two layout flaws at accessibility text sizes (the confirm button on the account type card, the account total in the import preview). Dropped: the Scotiabank PDF template (Scotiabank is connected). Map Plaid investment holdings for Scotiabank/RBC/Tangerine TFSA and RESP accounts; statement parsers for fund holdings and GIC confirmations; flag GICs for M2.3 detail capture From M1.2: fund holdings and GIC terms from statement PDFs; a Scotiabank PDF template if Claude reading proves unreliable or costly on it (Tangerine chequing and Mastercard templates were built in M1.2). From M1.3: an `unmapped_subtype` data-quality finding when Plaid reports an account subtype the mapping table lacks (today it falls back by type silently). From M1.8: pair TFSA/RESP contributions with the investment side once those rows are in the ledger. | FR-100 (prep), ADR-006 |
| M1.5 | **REA-1** my Sun Life own-account behaviour spec | `docs/re/my-sun-life.md`: where transaction history, fund holdings, unit prices and documents (RRSP receipts) live in my Sun Life; available exports; stable steps for a user-present export | ADR-016 |
| M1.6 | Sun Life adapter | Plaid if the Sun Life listing works for your plan; otherwise an import profile for my Sun Life exports/statements (contributions, employer match, fund switches, unit prices); group RRSP + DPSP as separate accounts From M1.2: Sun Life import profiles (contributions, employer match, fund switches, unit prices), moved here as decided. From M1.8: pair RRSP contributions with the Sun Life side. | FR-212 (prep) |
| M1.7 | Fast spend signals | App Intent *Log card purchase* + setup guide for the Wallet *Transaction* automation, card → account mapping, `wallet_tap` raw records matched to provider/statement rows, review list for unmatched taps. Optional email alerts: per-person `EmailRoute`s (ADR-022): forwarding addresses as plus-addresses on the household mailbox, IMAP poller with token routing, optional own-mailbox IMAP route (Gmail app password), forwarding-verification code shown in app, "Send test", iOS Settings → Email alerts; parsers for your banks' alert emails (amount/merchant/card); reconciliation against provider rows; two-household isolation test for `email_route`; a job on `MemberLeft` that ends the routes and taps of someone who leaves (M1.12) From M1.2: statements arriving by email; consider auto-commit of clean, reconciled imports from known profiles once this route exists. | FR-003 (latency), FR-380, FR-385, Module 22 (partial) |
| M1.8 | Transfers & categorization | Transfer pairing engine, rules engine (ordered, deterministic), merchant normalization, Haiku suggestion batcher with cache, correction → learned-rule proposal, bulk triage swipe UI, edit log From M1.2: manual transaction entry on iOS. **Built before M1.4 to M1.7** (Rahul, 2026-12-30), spec `docs/specs/M1.8.md`, in three PRs. PR 1 built: pairing, rules, merchant names, categories from wording, merchants and Plaid, `ledger classify` and `ledger coverage`. PR 2 built: search, edits, review, undo, rule proposals, Claude suggestions (off by default), console. PR 3 built: iOS (transactions, review, rules, activity, adding by hand). Only if coverage stays under 90%: a classifier trained on your corrections. Also: upgrade pillow and drop the `CVE-2026-137940` exception in `.github/workflows/security.yml` once a fixed release exists. | FR-020–032, FR-440/441 |
| M1.9 | Budgets | Budget/Line/Period, views over transactions (overlap without double counting), rollover, pace projection, pay-cycle & zero-based methods (Should), iOS Budgets screens PR 1 (backend and console) built 2027-01-01; PR 2 (iPhone) built 2027-01-01. Zero-based moved to M1.11. As built: `docs/specs/M1.9.md` §12 and §13. | FR-040–052, FR-443/444 |
| M1.10 | **REA-2** Recurring/subscription behaviour study | `docs/re/recurring-detection.md`: how leading apps handle variable amounts, annual renewals, price changes, cancellations (observable behaviour only) | ADR-016 |
| M1.11 | Recurring & subscriptions | Recurring engine (cadence fit, tolerance, price history), suspected→active flow, renewals, duplicate household subscriptions, historical spend From M1.9: known bills in the projection (today one that comes a few days early counts twice for those days), detected pay dates, irregular pay and an income baseline, and zero-based mode (FR-040 Should). From M1.12: a responsible person per bill. | FR-060–070 |
| M1.12 | Household sharing | Invites, roles, private/shared visibility (also filters private accounts out of `/v1/sync`, deferred from M0.7), member budgets, split/allocation, activity history From M1.8: hide a private account's side of a transfer. From M1.9: personal and member budgets; decide how private accounts count in a shared budget before a second person joins, as no ledger read filters on visibility today. PR 1 (privacy: levels, owners, database policies, sync; backend and console) built 2027-01-02, as built: `docs/specs/M1.12.md` §13. PR 2 (people: invites, roles, leaving, activity; backend and console) built the same day, §14; `DG_INVITES` stays off until PR 3 is on the phones. Next: PR 3 iPhone, PR 4 money, PR 5 iPhone for money. | FR-080–092 |
| M1.13 | Timeline & rule-based insights | FinancialEvent timeline, detector framework, first detectors (bill_due, price_increase, duplicate_charge, unusual_txn, budget_pace, connection_stale, balance_drift, scam_pattern rules), template narration, insight feed, APNs with notification budget & quiet hours From M0.6: push when a backup, offsite copy or drill fails. From M0.7: iOS background refresh of the sync cache. From M1.1: notifications for failing connections, `connection_stale` events, mass-failure suppression. From M1.2: the "manual balance not updated in 60 days" prompt. From M1.3: warn before a Plaid Item's consent expires, and when the Item budget reaches 8 of 10. From M1.9: budget alerts at thresholds, heading over, and under-used budgets. From M1.12: notices for a waiting join request (also in the console and the app, where you now have to look), someone who left, a large balance between members and a changed account level; reminders to the person responsible for a bill. | FR-283 (rules), Module 20 (partial), Module 26 (FR-420–422, 425) |
| M1.14 | Basic net worth | Daily snapshot (accounts only), history chart, liquid vs illiquid; first widget reading the App Group cache (decide its file-protection class, deferred from M0.7) From M1.12: household net worth counts Shared and Balance only accounts; a Private account counts only in its owner's own figure. Rivera's $1,163,350.00 includes Sam's private TFSA ($15,000), so split that expectation. | FR-190–194 |
| M1.15 | **MCP server (read)** | Streamable HTTP in the tailnet + stdio shim; tools: accounts, transactions, spending, budgets, recurring, events, insights, net worth; consent + audit From M0.6: add the `mcp` container and its Serve route to `infra/compose.prod.yaml` and `infra/tailscale/serve.json`. From M1.12: tools run with the view of the person asking, never the full view. | Module 27 (pulled forward), ADR-015 |
| M1.16 | Export & deletion | Full export, account disconnect keeping history, household delete with crypto-shred, user account deletion that also revokes the user's Sign in with Apple tokens (authorization-code exchange with the `.p8` key from `SecretStore`; App Store guideline 5.1.1(v); deferred from M0.4) From M1.2: CSV formula-injection escaping on export. From M1.12: delete or export the sealed accounts of someone who left, also when that person deletes their user account; delete a household that holds data. | NFR-009, NFR-012, NFR-035 |

**Exit test (2 weeks of real use):**
- At least 95% of your transactions arrive within 24 h with no manual entry (fallbacks included).
- At least 90% are auto-categorized correctly after 2 weeks of corrections.
- Every account has a health status.
- You received at least one genuinely useful alert.
- You answered three real questions about your money from Claude Desktop through MCP.

---

## Phase 2 — Wealth and planning

**Goal:** the whole balance sheet (investments, GICs, property, debt, registered room) is tracked, with forecasts and plans.

| ID | Milestone | Key outputs | PRD refs |
|---|---|---|---|
| M2.1 | Securities, prices, holdings | Security master, price jobs (provider holding prices, statement unit prices, manual), holdings projection, allocation, concentration, fees, double-count guard From M1.1: holding projection from `holding` raw records. From M1.4: read both Plaid's and the statements' `holding` records (skip those of an undone import: `import_batch.status`), investment activity kept raw (buys, sells, fees), and dividends and interest in non-registered accounts, which are missing from income until then. | FR-100–111, INV-03 |
| M2.2 | ACB engine (Canada) | Pooled ACB per person per security across non-registered accounts, ROC/reinvested distributions, superficial-loss flags, realized/unrealized gains | FR-102/103, FR-446, FR-112 |
| M2.3 | Fixed income & GICs | Instrument CRUD + statement parsing, the `fixed_income` engine (compounding, payout, day count, accrual, annual interest by tax year), maturity events 30/7/1 days, decision capture, renewal chain, ladder view From M1.4: start from the GIC terms kept from statements (`holding` raw records with a `gic` part); no maturity reminder exists until then. | FR-120–131, FR-448 |
| M2.4 | Liabilities & amortization | Mortgage/loan details, a Canadian amortization engine (semi-annual compounding for fixed), renewal events, prepayment modelling From M1.8: split mortgage and loan payments into interest and principal (today the whole payment is a debt payment, outside spending). From M1.9: mortgage interest as spending in budgets. | FR-143–145, FR-154 |
| M2.5 | Property & rental | Properties, valuations (dated, labelled estimate), leases, rental ledger via tags, `rental` engine (cash flow, NOI, yield, equity), vacancy/maintenance assumptions, T776-ready categorization | FR-140–160 |
| M2.6 | Contribution room | Room & events for TFSA/RRSP/FHSA/RESP (incl. CESG tracking), limits from rulesets, deadlines, over-contribution warnings & 1%/month exposure preview (labelled estimate; verify the rule in the ruleset with a citation), NOA import hook (manual until Phase 4) From M1.4: RESP grants arrive as `INVESTMENT_GRANT` rows. From M1.4: a "deposit reversal" on a fund account is booked as money out, but is not a withdrawal for tax (spec §16). | Module 17 (FR-330–339) |
| M2.7 | Goals | Goals, links, required savings, forecast completion, conflicts, simulations From M1.9: goals in zero-based budgets. From M1.12: goals with uneven contributions. | FR-170–180 |
| M2.8 | Cash-flow forecast & calendar | Forecast engine (recurring + budgets + events + maturities), low-balance detector, calendar UI, safe-to-spend | Module 18 (FR-340–346), FR-047, FR-275 |
| M2.9 | Debt planner | Avalanche/snowball/custom schedules, interest saved, payoff dates | Module 19 (FR-350–355) |
| M2.10 | Net worth & health (full) | Attribution of changes, health indicators, savings rate, emergency months, debt ratios | FR-195–203 |
| M2.11 | Retirement | Deterministic + seeded Monte Carlo engine, CPP/OAS start-age modelling from rulesets, pensions, inflation, sequence risk, chance of success | FR-210–224, FR-449 |
| M2.12 | Reports | Balance over time, Sankey cash flow, treemap, custom date ranges, CSV export | Module 21 (FR-370–376) |
| M2.13 | MCP tools (wealth) | Add read tools for all of the above | ADR-015 |

**Exit test:**
- Your net worth in DollarGuru matches a manual reconciliation within 0.5%.
- Each GIC's maturity value matches the bank's confirmation to the cent.
- The mortgage balance after the next payment matches the lender's within $1.
- Your TFSA and RRSP room matches CRA My Account, and RESP grant (CESG) totals match the RESP statements.

---

## Phase 3 — Guru (AI agent)

**Goal:** a trustworthy agent that explains, forecasts, simulates and proactively advises, with every number traceable to the engines.

| ID | Milestone | Key outputs | PRD refs |
|---|---|---|---|
| M3.1 | Agent runtime | `agent` container, sessions/turns/tool calls, SSE streaming, context card + prompt caching, token budget; LLM spend view in the console (`agent_turn.tokens` × price table; deferred from M0.8). From M0.6: add the `agent` container and its Serve route. From M1.2: the spend view also reads `llm_usage` (statement reading; Ops › Sync already shows this month's totals). | FR-270–273, NFR-024 |
| M3.2 | Tool layer v1 | Typed read/simulate tools over the application services (shared with MCP) | FR-271 |
| M3.3 | Guards | Faithfulness checker, perimeter classifier, certainty labelling, action-honesty rewrite, PII minimization | FR-284, FR-288, ADR-009 |
| M3.4 | Approvals | Propose tools → ApprovalRequest → approve/reject UI (iOS + console); audit | FR-289 |
| M3.5 | Narration | Haiku narration of insights from facts; weekly digest; insight feed with approve-before-act | Module 20 (FR-360–367) |
| M3.6 | Scenario simulator | Engines for prepay vs invest, RRSP vs TFSA (marginal-rate placeholder until Phase 4), sell vs keep rental, GIC options, refinance | Appendix simulator |
| M3.7 | Purchase advisor | Workflow + `simulate_purchase`, alternatives, record decision, outcome checks | FR-300–315 |
| M3.8 | Detectors v2 | idle_cash, goal_off_track, rental_noi_drop, mortgage_renewal, savings finder | FR-274–282, FR-445 |
| M3.9 | Memory & preferences | Consent-gated MemoryItems, Settings to view/delete, tone settings | FR-286, FR-451 |
| M3.10 | Evals harness | 150-question Rivera eval set, graders, CI gate | ADR-019 |
| M3.11 | Credit score import & scam detection v2 | Score import (screenshot/PDF), LLM-assisted scam explanation over rule hits | Module 24 (import), FR-423/424 |

**Exit test (30 days):**
- At least 20 real questions answered with 0 faithfulness failures in the audit.
- At least 70% of the insights you received are rated useful.
- At least one decision recorded, with its outcome check scheduled.

---

## Phase 4 — Canadian tax

**Goal:** year-round tax intelligence and a filing pack that makes filing your own return a checking exercise.

| ID | Milestone | Key outputs | PRD refs |
|---|---|---|---|
| M4.1 | Tax context & profiles | TaxProfile per person per year, residency (CA basic), dependants, province-on-Dec-31 | FR-230–233 |
| M4.2 | Document vault | Full Document/Extraction/EvidenceLink, Share Extension, camera capture, review queue, tax-year organization, retention controls From M1.8: attachments on transactions (FR-029). | Module 13 (FR-250–264) |
| M4.3 | Slip parsers | Templates for T4, T4A, T5, T3, T5008, RRSP/FHSA receipts, T2202, donation receipts, NOA (built from your own documents) | FR-243–244 |
| M4.4 | **REA-3** Tax-software interoperability study | `docs/re/tax-software-import.md`: which import formats your chosen certified software accepts (e.g. prior-year files, slip import); feasibility of producing an importable file vs a worksheet | ADR-014/016 |
| M4.5 | `tax_ca` engine | Federal + ON (then other provinces) T1 lines, credits, CPP/EI overpayment, OAS clawback, pension splitting flag, capital gains from ACB, GIC annual accrual, rental T776, versioned rulesets; golden vectors (CRA examples, oracles, your past returns) | FR-240–242, FR-245 |
| M4.6 | TaxItems discovery | Medical (12-month window choice), donations (carry-forward), childcare, moving, home office, union dues, tuition transfer: eligibility tri-state + evidence | FR-234–240, FR-247 |
| M4.7 | Tax scenarios | Marginal rate tool, RRSP contribution what-ifs, pension splitting what-if, donation timing | FR-242, FR-337 |
| M4.8 | Benefits & notices | CCB / GST-HST credit / provincial benefit schedules (from rulesets), NOA parsing → room reconciliation, instalment reminders | Module 25 (FR-410–416), FR-339 |
| M4.9 | Filing pack | Line-by-line worksheet PDF + slip summary + missing-document checklist; status tracking; post-filing NOA comparison | FR-246, FR-248 |
| M4.10 | Email receipts | Receipts/bills via each person's email routes → documents → evidence matching | Module 22 (FR-380–385) |
| M4.11 | Advisor access | Read-only, scoped, expiring grants; accountant view of the filing pack | Module 23 (FR-390–395) |

**Exit test (your 2026 tax year, filed in spring 2027):**
- DollarGuru's estimate matches the certified software's result within $5 per person.
- No slip is missed.
- The NOA matches the filed return and updates contribution room automatically.

---

## Distribution Gate (between Phase 4 and any public release)

Carried in from M0.7: automate TestFlight/App Store uploads (App Store Connect API key in `SecretStore`, fastlane or Xcode Cloud).

See ADR-020. This is a project of its own (infra migration, commercial connectors, privacy program, legal review of the advice perimeter, filing path, business model). It is planned only after the Phase 4 exit test passes.

---

## Phase 5 — US expansion (designed, not scheduled)

| Area | Hook already in place | Work when scheduled |
|---|---|---|
| Accounts | `jurisdiction`, `currency`, US registered-plan enums reserved | US institutions in routing; FinanceKit adapter (US Apple Card/Cash/Savings); paid aggregator |
| Investments | Lot model alongside ACB pools | US lot methods (FIFO/specific ID), wash-sale flags, 1099-B import |
| Tax | `Jurisdiction` protocol; `TaxSlip.slip_type` open enum; `RuleSetVersion` per jurisdiction | `tax_us` federal + state plugins, W-2/1099 parsers, US filing partner (embedded e-file vendor) |
| Retirement | Plan model is jurisdiction-neutral | Social Security, 401(k)/IRA rules |
| Ledger | Two rows in different currencies can be linked by hand with an implied rate (M1.8 schema) | From M1.8: automatic pairing across currencies; manual transactions in a foreign currency (FR-030) |

## Phase 6 — Cross-border intelligence (designed, not scheduled)

| Area | Hook | Work |
|---|---|---|
| Residency | `ResidencyPeriod` multi-period | Part-year residency workflows, flags for treaty tie-breaker *facts* (never a determination) |
| Income | Jurisdiction on accounts and slips; FX with source and date | Duplicate-income guard in consolidation; source-of-income tagging |
| Credits | `ForeignTaxPaid` | FTC calculation both directions, with professional review |
| Reporting | `ForeignAssetReport` | T1135 / FBAR / Form 8938 threshold monitoring as detectors |
| Coordination | `CrossBorderLink` | Coordinated filing packs per jurisdiction; reviewer workflow (AccessGrant `read_tax`) |
