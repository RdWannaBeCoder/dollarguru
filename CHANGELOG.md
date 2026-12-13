# Changelog

All notable changes, one entry per milestone. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added — M0.2 Core primitives (`docs/specs/M0.2.md`)
- `core/money.py`: immutable `Money(amount_minor: int, currency: Currency)`. Refuses floats, bools and Decimals; stays within PostgreSQL BIGINT; same-currency arithmetic and ordering only (`CurrencyMismatchError` otherwise); `Money.of` refuses extra decimals unless a `Rounding` is named; `scale(factor, rounding)`; largest-remainder `allocate` that always sums exactly (INV-01); JSON as `{"amount": "123.45", "currency": "CAD"}`.
- `core/currency.py`: `Currency` with ISO 4217 minor units and an immutable `CurrencyRegistry` (built-in default until M0.5 loads the DB table).
- `core/decimals.py`: `Rounding` modes with no default, declared scales matching the DDL (`FX_RATE` 18,10, `UNIT_PRICE` and `QUANTITY` 20,8, `INTEREST_RATE` 9,6, `CONFIDENCE` 4,3), `quantize`, `ensure_fits` and a float-refusing `to_decimal`, all in a local decimal context.
- `core/fx.py`: `FxRate` (1 base = rate quote, BoC convention) with `FxSource`, `inverse()`, `cross()` through a shared currency (same date and source required, legs kept in `derived_from`), and `convert()` that rounds once and keeps the rate on the result (`Converted`).
- `core/provenance.py`: `DataSource` and `Certainty` (tested against the SQL enums), FR-288 labels, `Provenance` value object and `ProvenanceFields` Pydantic mixin with UTC-normalised timestamps.
- `core/ids.py` (UUID v7 typed ids, `SystemIdGenerator`; a reproducible `SeededIdGenerator` for tests in `backend/tests/support/`), `core/clock.py` (`Clock`, `SystemClock`, `FixedClock`, `SteppingClock`; "today" in America/Toronto), `core/hashing.py` (canonical JSON and `inputs_hash`), `core/engine.py` (`EngineResult` with `engine_version` and `inputs_hash`), `core/money_json.py` (`MoneyField` Pydantic type), `core/errors.py`.
- Unit and Hypothesis property tests for core (allocation sums, FX rounding bound ≤ 0.5 minor unit, round-trip bounds, hash stability); `make test` now also requires 100% coverage of `core/`.
- Ruff banned-API rules extended to `core/` (only `clock.py` and `ids.py` may read the clock or make ids); pydantic added as the first runtime dependency.

### Changed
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

### Changed
- Backend runtime moved from Python 3.13 to 3.14 (docs 02, 03, 04 updated).
- The AI agent and orchestrator are renamed **Guru** (formerly "AI CFO" / "CFO orchestrator") in the docs, README, CLAUDE.md and PRD v2.2 (v2.1 archived).
- Fast spend signals (ADR-022): Apple Wallet taps via the Shortcuts *Transaction* automation are primary; bank-alert email is optional and configured per person (`EmailRoute`: forwarding address by default, own-mailbox IMAP optional). `data_source` gains `wallet_tap` in `docs/schema/001_core.sql`.
- Deployment modes (ADR-023, `docs/10-deployment-modes.md`): local Mac (default) and AWS `ca-central-1`, with monthly cost estimates; optional milestone M0.9.
