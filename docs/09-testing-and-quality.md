# 09 · Testing and Quality

| Layer | What | Tooling | Gate |
|---|---|---|---|
| Engines | Unit + **property tests** for INV-01…10 (split sums, transfer netting, no double counting, idempotency, reproducibility, room never clamped) | pytest, Hypothesis | 100% of engine lines covered; property suites run on every PR |
| Financial accuracy | **Golden vectors**: GIC maturity values (bank confirmations), amortization (lender statements), ACB (manual worked examples), tax (CRA examples, `canatax`/`t4127-engine` as oracles, your past returns) | `tests/golden/<engine>/<year>/*.yaml` | Must pass before a ruleset or engine version is activated |
| Persistence | Migrations up/down, RLS isolation across two seeded households (INV-07), outbox delivery at-least-once + idempotent consumers | pytest + testcontainers Postgres | PR |
| Adapters | Recorded, scrubbed fixtures per adapter; contract tests for `project()`; nightly live smoke test against your real connections (prod, read-only) reporting to healthchecks | vcrpy-style cassettes | PR (fixtures), nightly (live) |
| API | Schema conformance, auth/permission matrix, idempotency keys, `oasdiff` breaking-change check | Schemathesis, oasdiff | PR |
| Agent | Eval set (≈150 Qs), faithfulness = 100%, perimeter violations = 0, helpfulness rubric | Own harness + Opus grader | PR touching prompts/tools/models |
| iOS | Snapshot tests per screen (compared with the PRD v2.1 mockups as design reference), view-model unit tests, XCUITest for sign-in, connect account, categorize, approve proposal | swift-snapshot-testing, Swift Testing, XCUITest | PR (ios workflow) |
| Security | `bandit`, `pip-audit`, Dependabot, secret scanning, container scan (Trivy) | GitHub Actions | PR + weekly |
| Operations | Backup restore drill monthly; sync success rate per connection; job latency; LLM spend | Scheduled jobs + healthchecks | Alert on failure |

**Seed data.** `seed/rivera_household.yaml` reproduces every number in the PRD screens. A test asserts that the API returns those numbers, so the mockups, the engines and the API stay consistent.

**Accuracy budget (personal phase targets):**
- categorization ≥ 90% after 2 weeks
- recurring precision ≥ 95%
- forecast 14-day MAE ≤ 5% of the average balance
- GIC values to the cent
- mortgage within $1
- tax estimate within $5 per person
