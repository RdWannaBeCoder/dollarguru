# CLAUDE.md — DollarGuru

You are building **DollarGuru**, AI-powered personal finance intelligence for Canadian households (iOS first), with **Guru** as its AI agent (formerly "CFO orchestrator"). The product spec is `docs/prd/DollarGuru PRD v2.2.pdf`. The engineering design is `docs/00-overview.md` through `docs/10-deployment-modes.md`. **Read `docs/00-overview.md` and the milestone's section of `docs/07-phase-plan.md` before starting any task.**

## Working agreement
- Work one milestone at a time (`M<phase>.<n>`). Start by writing `docs/specs/M<id>.md` (FRs covered, API changes, migrations, tests, open questions) and stop for review unless told to proceed.
- Order inside a milestone: engines → domain/application services → persistence/migrations → API → worker jobs → iOS → docs.
- Definition of done: tests green (unit, property, integration), `openapi/openapi.json` regenerated with no unintended breaking changes, reversible migrations, iOS snapshot tests for new screens, `CHANGELOG.md` updated.
- Use the synthetic **Rivera household** (`seed/rivera_household.yaml`) for all dev and test data. Never use real credentials or real financial data in dev or tests.

## Non-negotiables (CI enforces most of these)
1. **No floats for money.** Use `Money(amount_minor:int, currency)`. Rates, FX and prices are `Decimal` with declared scale. Money in JSON is a decimal string.
2. **No money movement, ever.** No payment, transfer, bill-pay, trading or order-placement code, SDKs or credential scopes (INV-10, import-linter contract).
3. **Engines are pure.** `engines/` does no I/O, uses no DB, no clock (pass `as_of`) and no randomness without a seed. Every engine result carries `engine_version` and `inputs_hash`.
4. **The LLM never computes numbers.** Agent and insight text may only contain numbers present in tool results or `facts`. The faithfulness guard must pass.
5. **Provenance on every financial fact** (`source`, `source_ref`, `certainty`, timestamps). Never overwrite facts: append annotations or new raw records.
6. **Tenancy:** every user-data table has `household_id` with RLS. Every DB session sets `app.household_id`. Write a two-household isolation test for every new table. The only exception is **user-scoped** sign-in tables (`auth_device`, `auth_session`, `webauthn_credential`, `idempotency_key`): they are keyed by `user_id`, use RLS on `app.user_id`, and get a two-user isolation test. Only process wiring (`entrypoints/`) may open the `dg_auth` connection.
7. **Secrets** only through `SecretStore`. Never log tokens, account numbers or document contents.
8. **Rulesets** (`backend/src/dollarguru/rulesets/<jurisdiction>/<year>/`) hold every tax limit, rate and deadline, with a `source` citation. Do not hard-code statutory numbers in code.
9. **Context boundaries:** one context never imports another's `infrastructure`. Cross-context work goes through application services or outbox events.
10. **The advice perimeter:** the agent does not recommend specific securities to buy or sell.

## Reverse engineering
Follow `docs/08-reverse-engineering-playbook.md`. REA runs in a separate session outside this repo. Only the resulting `docs/re/<target>.md` behaviour spec comes into the repo. Never copy third-party code or text.

## Commands
- `make setup` / `make check` (lint + type + arch + test, same as CI) / `make fmt`
- `make arch`: import-linter layering contracts + INV-10 money-movement check. After adding a context, run `make contracts`.
- `make dev`: compose up (dev profile) + seed Rivera (M0.3)
- `make test` / `make test-golden` / `make evals`
- `make openapi`: regenerate and diff the contract (M0.3/M0.4)
- `make migrate`: run Alembic migrations (M0.3)
- `uv run python -m dollarguru.entrypoints.cli dev-token --user alex_user`: dev-only tokens for a Rivera user (M0.4)
- `make refdata`: load system reference data and new ruleset versions, as the owner role (M0.5)
- `infra/scripts/deploy.sh`: production deploy over Tailscale (only when asked)

## Style
Python: Ruff and Pyright strict in `core/` and `engines/`; small modules; dataclasses/Pydantic for DTOs. Swift: Swift 6 strict concurrency, `@Observable`, no force unwraps in feature code. Prefer clarity over cleverness, and comment the *why* for financial rules, linking the ruleset citation.
