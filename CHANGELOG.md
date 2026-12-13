# Changelog

All notable changes, one entry per milestone. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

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

### Changed
- Backend runtime moved from Python 3.13 to 3.14 (docs 02, 03, 04 updated).
- The AI agent and orchestrator are renamed **Guru** (formerly "AI CFO" / "CFO orchestrator") in the docs, README, CLAUDE.md and PRD v2.2 (v2.1 archived).
- Fast spend signals (ADR-022): Apple Wallet taps via the Shortcuts *Transaction* automation are primary; bank-alert email is optional and configured per person (`EmailRoute`: forwarding address by default, own-mailbox IMAP optional). `data_source` gains `wallet_tap` in `docs/schema/001_core.sql`.
- Deployment modes (ADR-023, `docs/10-deployment-modes.md`): local Mac (default) and AWS `ca-central-1`, with monthly cost estimates; optional milestone M0.9.
