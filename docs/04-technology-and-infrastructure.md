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
| Job queue / scheduler | Procrastinate (pinned 3.12; schema vendored into migration `0004_procrastinate`) | Postgres-backed; transactional enqueue with the outbox; periodic tasks. Worker queue connection as `dg_queue`; the app role can only defer (M0.5) |
| Money/decimal | stdlib `decimal` + own `Money` type | Exactness (ADR-004) |
| Data/stats | NumPy (Monte Carlo, vectorized amortization), Polars for reports | Fast; Monte Carlo is seeded |
| Files | `ofxtools` (OFX/QFX), stdlib `csv`, `pypdf` / `pdfplumber` (PDF statements) | Free; handles Canadian bank exports |
| Email | `imap-tools` (IMAP polling of the household forwarding mailbox and of optional per-person IMAP routes), `mail-parser`; AWS mode reads SES-received messages from S3 | Build instead of paying for an inbound-email service (ADR-022) |
| HTTP clients | `httpx` (async), `tenacity` (retries) | |
| Connectors | `plaid-python` (official) for Scotiabank, Tangerine, RBC (and Sun Life if listed); statement/CSV parsers per institution; Questrade and Wealthsimple adapters deferred | See ADR-006 |
| LLM | `anthropic` SDK; Claude Agent SDK (Python) for Guru's orchestrator loop | Tool use, prompt caching, streaming |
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
| Architecture | XcodeGen `ios/project.yml` (the `.xcodeproj` is generated, not committed); feature modules in a local Swift package `DGKit` (`DGDesign`, `DGModels`, `DGAPI`, `DGStore`, `DGAuth`, `DGFeatures`); `@Observable` view models; no third-party state framework. Packages pinned to exact versions (M0.7) |
| Networking | `swift-openapi-generator` + `swift-openapi-urlsession` (client generated from `openapi.json`) |
| Local store | GRDB.swift (SQLite) in an App Group container, shared with widgets |
| Capture/OCR | VisionKit document camera, Vision text recognition (plus document recognition on iOS 26) |
| Security | Keychain: refresh token readable only with the current Face ID set (`.biometryCurrentSet`, this device only), so the Face ID lock is enforced by the Keychain; no passcode fallback; App Attest key signs every refresh; App Transport Security (HTTP only to localhost in Debug); no certificate pinning (Tailscale's Let's Encrypt certificates rotate); Tailscale app for network reachability in the personal phase |
| Extensions | WidgetKit (net worth, safe-to-spend, next GIC maturity), Share Extension (receipts/statements), Notification Service Extension (rich insight pushes), App Intents ("Hey Siri, can I afford…", and *Log card purchase* for the Wallet *Transaction* automation, ADR-022) |
| Quality | Swift Testing, `swift-snapshot-testing` (screen snapshots against the PRD mockups), XCUITest for critical flows |
| Build/distribute | Xcode 26; CI job `ios` on `macos-26` builds and tests unsigned; TestFlight uploads from Xcode Organizer on your Mac (`docs/runbooks/ios-release.md`); upload automation deferred to the Distribution Gate |

### Infrastructure (`infra/`)

| Concern | Choice |
|---|---|
| Compute | **Your Mac** (Apple silicon) as the production host (ADR-021). Portable targets: another Mac, a Mac mini, or a Linux VM (Ubuntu 24.04 LTS; 2 vCPU / 2–4 GB is enough for two users). **AWS mode** (ADR-023): EC2 `t4g.small` + RDS for the personal profile, ECS Fargate for distribution; see `10-deployment-modes.md` |
| Runtime | Docker Compose v2 on a macOS Docker runtime (OrbStack, Docker Desktop or Colima), started at login by launchd; Docker Engine + systemd on Linux. **Multi-arch images** (arm64 + amd64), built locally on the host; GHCR optional |
| Network | Tailscale (free personal plan) on the host and the iPhone; services bound to the Tailscale interface only; `tailscale serve` HTTPS on a stable name `dollarguru.<tailnet>.ts.net` (the name moves with the host); macOS firewall on |
| IaC / host setup | `infra/hosts/<host>.env` profiles; `infra/hosts/macos/` (launchd plists: stack, backup, drill; setup script) and `infra/hosts/linux/` (systemd units, cloud-init); OpenTofu modules kept for the cloud-VM target only |
| Database | PostgreSQL 19 container with a named volume and `pg_stat_statements`; modest memory settings (shared with your desktop apps) |
| Backups | restic (client-side encrypted) → external drive nightly; a second rotated offsite drive; cloud bucket opt-in only; monthly automated restore drill; `make migrate-host` reuses the same backup/restore path |
| CI/CD | GitHub Actions for lint → type-check → test only (synthetic data). Deploy is local on the host: `make prod-deploy` (build, migrate, restart, health check, auto-rollback) |
| Monitoring | Local: console health page (jobs, syncs, last backup, last drill) + push alert to your phone on failure. Optional and off by default: Healthchecks.io heartbeats (no financial data), Sentry with PII scrubbing |
| Secrets | age-encrypted `secrets.age` (kept outside git or encrypted in it); master key in the macOS Keychain on a Mac host (`SecretStore=keychain`), tmpfs on Linux; AWS mode uses Secrets Manager and a KMS key (`SecretStore=aws`, ADR-023) |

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
| Email forwarding (22) | **Build:** per-person forwarding addresses as plus-addresses on one household mailbox, polled over IMAP; optional per-person IMAP | Build: SES email receiving on a DollarGuru domain (already used in AWS mode); Gmail/Outlook OAuth for the IMAP route | ADR-022 |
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
| Hosting | Self-hosted on your Mac (ADR-021) | $0 (electricity aside) |
| Backups | External drive(s), one-time purchase; cloud bucket opt-in | $0/month |
| Anthropic API | Haiku 5.5 for categorization and insight narration; Sonnet 5.5 for chats, with prompt caching on the context card | About US$2–10 for two users chatting a few times a day; set a **hard budget cap** in the Anthropic console |
| Apple Developer Program | US$99/year | about US$8 |
| Plaid | Trial plan, ≤10 Items | $0 |
| BoC Valet, Tailscale personal (optional: Healthchecks.io, Sentry) | Free tiers / free APIs | $0 |
| Domain (optional) | | about US$1 |
| **Total** | | **about US$10–20/month** |

Hosting in **AWS mode** instead (ADR-023, `ca-central-1` list prices, Dec 2026, before HST): about **US$42/month** for the personal profile (EC2 `t4g.small`, RDS `db.t4g.micro`, S3, KMS, Secrets Manager, SES), so about US$53–61 all-in; about US$246/month hosting for the distribution profile. Line-by-line costs are in `10-deployment-modes.md`.

Track actual LLM spend in the app: `agent_turn.tokens` × price table, shown in the console.

---

## 4. Environments

| Env | Where | Data | Purpose |
|---|---|---|---|
| `dev` | Your Mac (Docker Compose, same compose file with a `dev` profile) | Synthetic "Rivera household" seed (the PRD screen data) + scrubbed fixtures | Claude Code's working environment; all tests |
| `prod` | Your Mac, Compose project `dollarguru-prod` (portable to a Mac mini or VM) | Your real data | Daily use |
| `restore-drill` | Ephemeral Compose project on the host | Last night's backup | Monthly automated restore test; doubles as the host-migration rehearsal |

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
├── infra/ (compose.yaml, compose.prod.yaml, compose.drill.yaml, postgres/, tailscale/, hosts/, scripts/, tofu/)
├── seed/ (rivera_household.yaml, categories.yaml, institutions.yaml, merchants.yaml)
└── .github/workflows/ (backend.yml, ios.yml, deploy.yml, nightly.yml)
```
