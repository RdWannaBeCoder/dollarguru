# 04 · Technology and Infrastructure Choices

The full stack, the build-vs-buy call for every capability, and the running costs for the personal phase. Version numbers are minimums; pin exact versions in lockfiles (`uv.lock`, `Package.resolved`).

---

## 1. Stack

### Backend (`dollarguru` Python package)

| Concern | Choice | Why |
|---|---|---|
| Language/runtime | Python 3.14, `uv` for env and lockfile | Fast, reproducible installs; one tool for workspace management |
| Web framework | FastAPI + Pydantic v2 | Typed contracts, OpenAPI generation, SSE for chat |
| ORM / migrations | SQLAlchemy 2.0 (typed, async) + Alembic | Mature; works with RLS session variables |
| DB driver | psycopg 3 (async) | Native Postgres features |
| Job queue / scheduler | Procrastinate | Postgres-backed; transactional enqueue with the outbox; periodic tasks |
| Money/decimal | stdlib `decimal` + own `Money` type | Exactness (ADR-004) |
| Data/stats | NumPy (Monte Carlo, vectorized amortization), Polars for reports | Fast; Monte Carlo is seeded |
| Files | `ofxtools` (OFX/QFX), stdlib `csv`, `pypdf` / `pdfplumber` (PDF statements) | Free; handles Canadian bank exports |
| Email | `imap-tools` (IMAP polling), `mail-parser` | Build instead of paying for an inbound-email service |
| HTTP clients | `httpx` (async), `tenacity` (retries) | |
| Connectors | `plaid-python` (official) for Scotiabank, Tangerine, RBC (and Sun Life if listed); statement/CSV parsers per institution; Questrade and Wealthsimple adapters deferred | See ADR-006 |
| LLM | `anthropic` SDK; Claude Agent SDK (Python) for the orchestrator loop | Tool use, prompt caching, streaming |
| MCP | `mcp` (official Python SDK), streamable HTTP + stdio | ADR-015 |
| Crypto | `pynacl` (libsodium), `pyrage` / `age` CLI for the vault | Envelope encryption |
| Auth | Own implementation: Apple identity-token verification (`pyjwt` + Apple JWKS), `webauthn` (passkeys) | Small, standard, no vendor |
| Push | Own APNs HTTP/2 client (`httpx[http2]`) + `.p8` token auth | Free, direct |
| Console UI | Jinja2 + HTMX + a small CSS file (DollarGuru tokens from the PRD screens) | No build step |
| Quality | Ruff, Pyright (strict on `core/` and `engines/`), pytest, Hypothesis, `import-linter`, `oasdiff`, `bandit`, `pip-audit` | |
| Logging/telemetry | structlog (JSON), OpenTelemetry SDK (optional), Sentry SDK with PII scrubbing | |

### iOS (`ios/`)

| Concern | Choice |
|---|---|
| Language/UI | Swift 6 (strict concurrency), SwiftUI, Swift Charts, iOS 26 minimum |
| Architecture | Feature modules in a local Swift package `DGKit` (`DGDesign`, `DGModels`, `DGAPI`, `DGStore`, `DGFeatures/*`); `@Observable` view models; no third-party state framework |
| Networking | `swift-openapi-generator` + `swift-openapi-urlsession` (client generated from `openapi.json`) |
| Local store | GRDB.swift (SQLite) in an App Group container, shared with widgets |
| Capture/OCR | VisionKit document camera, Vision text recognition (plus document recognition on iOS 26) |
| Security | Keychain (refresh token), LocalAuthentication (Face ID), App Transport Security; Tailscale app for network reachability in the personal phase |
| Extensions | WidgetKit (net worth, safe-to-spend, next GIC maturity), Share Extension (receipts/statements), Notification Service Extension (rich insight pushes), App Intents ("Hey Siri, can I afford…") |
| Quality | Swift Testing, `swift-snapshot-testing` (screen snapshots against the PRD mockups), XCUITest for critical flows |
| Build/distribute | Xcode 26; TestFlight (internal testers = household); fastlane optional; Xcode Cloud free tier optional |

### Infrastructure (`infra/`)

| Concern | Choice |
|---|---|
| Compute | One VM, 2 vCPU / 4 GB / 80 GB, Ubuntu 24.04 LTS, in the Toronto region |
| Runtime | Docker Engine + Compose v2; images built in CI and pushed to GHCR (private) |
| Network | Tailscale (free personal plan): VM, iPhone, Mac and the CI runner via `tailscale/github-action`; host firewall denies everything except `tailscale0`; Caddy with an internal CA cert, or a Tailscale HTTPS cert (`*.ts.net`) |
| IaC | OpenTofu (VM, firewall, DNS, bucket) + cloud-init; idempotent `infra/scripts/bootstrap.sh` |
| Database | PostgreSQL 17 container with a named volume and `pg_stat_statements`; tuned for 4 GB |
| Backups | restic → S3-compatible bucket in a Canadian region; nightly; monthly automated restore test |
| CI/CD | GitHub (private repo) + GitHub Actions: lint → type-check → test → build → push → deploy over Tailscale SSH (`deploy.sh`: pull, migrate, rolling restart, health check) |
| Monitoring | Healthchecks.io (free) pings from scheduled jobs; Sentry (free developer tier); Grafana + Loki optional once there is a reason |
| Secrets | age-encrypted `secrets.age` in the repo; master key from your password manager entered at deploy |

---

## 2. Build vs buy, capability by capability

Rule (ADR-016): **build when it is cheaper over 24 months and adds no compliance exposure you cannot carry.** "Free API" counts as build (no vendor bill).

| Capability (PRD module) | Personal phase (0–4) | At the Distribution Gate | Notes |
|---|---|---|---|
| Bank/card aggregation (1) | **Buy, $0:** Plaid Trial (10 Items) + **build** file/email fallbacks | Buy: Flinks / paid Plaid / accredited open banking | No Canadian aggregator is free at scale; at personal scale it is free |
| Brokerage data (1, 6) | **Buy, $0:** Plaid Trial for bank-held TFSA/RESP and Sun Life; **build** statement parsers | Buy: SnapTrade (brokerages); Wealthica/Flinks Investments | The unofficial client is not distributed (ADR-020) |
| Connection health and repair (16) | **Build** | Build | Same code |
| Categorization + rules (2) | **Build:** rules engine + Haiku suggestions | Build | Your corrections are the training data |
| Transfers, dedupe (2) | **Build** | Build | Pure engines |
| Budgets, recurring, subscriptions (3, 4) | **Build** | Build | |
| Household and permissions (5) | **Build** | Build | |
| Holdings, ACB, prices (6) | **Build:** provider/statement unit prices (mutual funds, Sun Life funds); ACB engine | Buy a market-data feed (licensing for redistribution) | Personal display of quotes from your own broker API is fine; redistribution needs a licence |
| GIC engine, ladder (7) | **Build** | Build | Differentiator |
| Property, mortgage, rental (8) | **Build** (manual values) | Consider a valuation data licence | Teranet-type AVMs are lender-only, per the research |
| Goals, net worth, retirement (9–11) | **Build** | Build | |
| Tax estimate + TaxItems (12) | **Build** | Build | Differentiator |
| Tax filing (12) | **Use free certified software** with the FilingPack | Buy: certified partner, *or* build + certify | ADR-014 |
| Document OCR (13) | **Build:** on-device Vision + templates + Claude vision | Re-evaluate | |
| AI agent (14, 15, 20) | **Build** on the Claude API | Build | Pay per token |
| FX (all) | **Build** on Bank of Canada Valet (free) | Same | |
| Cash-flow calendar, debt planner, reports (18, 19, 21) | **Build** | Build | |
| Email forwarding (22) | **Build:** IMAP polling of a dedicated mailbox | Build: inbound email (SES/Cloudflare) | |
| Advisor access (23) | **Build** | Build | |
| Credit score (24) | **Build:** import | Buy: bureau partner | |
| Benefits, CRA notices (25) | **Build:** NOA parser, benefit schedules from rulesets | Build | |
| Fraud alerts (26) | **Build:** rules | Build + ML | |
| MCP connector (27) | **Build in Phase 1** | Build (OAuth for public clients) | ADR-015 |
| Push | **Build:** APNs direct | Same | |
| Auth | **Build:** SIWA + passkeys | Same + optional IdP | |
| Monitoring | Free tiers | Paid tiers | |

---

## 3. Running costs, personal phase (estimates; verify at setup)

| Item | Basis | Rough monthly |
|---|---|---|
| VM (Canada, 2 vCPU/4 GB) | Commodity VPS pricing | about US$12–25 |
| Object storage for backups | Tens of GB | about US$1–5 |
| Anthropic API | Daily insight narration + categorization batches + ~10–30 chats/day; prompt caching on the context card | Set a **hard budget cap** in the Anthropic console; expect single- to low-double-digit dollars/month at this volume |
| Apple Developer Program | US$99/year | about US$8 |
| Plaid | Trial plan, ≤10 Items | $0 |
| BoC Valet, Tailscale personal, Healthchecks.io, Sentry developer | Free tiers / free APIs | $0 |
| Domain (optional) | | about US$1 |
| **Total** | | **about US$25–60/month** |

Track actual LLM spend in the app: `agent_turn.tokens` × price table, shown in the console.

---

## 4. Environments

| Env | Where | Data | Purpose |
|---|---|---|---|
| `dev` | Your Mac (Docker Compose, same compose file with a `dev` profile) | Synthetic "Rivera household" seed (the PRD screen data) + scrubbed fixtures | Claude Code's working environment; all tests |
| `prod` | The VM | Your real data | Daily use |
| `restore-drill` | Ephemeral DB on the VM | Last night's backup | Monthly automated restore test |

**Never point `dev` at real provider credentials.** Plaid Sandbox and recorded fixtures cover development. A separate Plaid team for production keeps the Trial Items for real accounts only.

---

## 5. Repository layout

```
dollarguru/                        # monorepo (private GitHub)
├── CLAUDE.md                      # instructions for Claude Code (from this pack)
├── docs/                          # this pack + docs/re/ (REA findings) + docs/runbooks/
├── backend/
│   ├── pyproject.toml uv.lock
│   ├── src/dollarguru/ (core, contexts, engines, entrypoints, rulesets)
│   ├── migrations/ (alembic)
│   └── tests/ (unit, property, golden, integration, evals)
├── ios/
│   ├── DollarGuru.xcodeproj
│   ├── App/  Widgets/  ShareExtension/  NotificationService/
│   └── Packages/DGKit/
├── openapi/openapi.json           # generated, committed, diffed in CI
├── infra/ (compose.yaml, Caddyfile, tofu/, scripts/, backup/)
├── seed/ (rivera_household.yaml, categories.yaml, institutions.yaml, merchants.yaml)
└── .github/workflows/ (backend.yml, ios.yml, deploy.yml, nightly.yml)
```
