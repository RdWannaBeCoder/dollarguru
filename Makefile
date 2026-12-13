# DollarGuru developer commands. `make check` runs exactly what CI runs.
.DEFAULT_GOAL := help
SHELL := bash
UV := uv run --locked

.PHONY: help setup lint fmt type arch contracts test test-integration test-golden evals cov check \
	openapi openapi-check dev dev-secrets dev-env dev-down migrate refdata schema schema-check

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

setup: ## Install the locked toolchain and git hooks
	uv sync --locked
	$(UV) pre-commit install

lint: ## Ruff lint + format check
	$(UV) ruff check .
	$(UV) ruff format --check .

fmt: ## Apply ruff fixes and formatting
	$(UV) ruff check --fix .
	$(UV) ruff format .

type: ## Pyright (strict in core/ and engines/)
	$(UV) pyright

contracts: ## Regenerate .importlinter after adding a context
	$(UV) python tools/gen_import_contracts.py

arch: ## Layering contracts and INV-10 (no money movement)
	$(UV) python tools/gen_import_contracts.py --check
	$(UV) lint-imports
	$(UV) python tools/check_money_movement.py

test: ## Unit, property and architecture tests; core/, engines/ and identity domain stay at 100% coverage
	$(UV) pytest --ignore=backend/tests/golden --ignore=backend/tests/evals -m "not integration" \
		--cov=backend/src/dollarguru/engines --cov=backend/src/dollarguru/core \
		--cov=backend/src/dollarguru/contexts/identity/domain --cov-report=term-missing --cov-fail-under=100

# pytest exits 5 when it collects nothing; an empty suite is fine until engines and the agent exist.
test-golden: ## Golden-vector accuracy tests
	$(UV) pytest backend/tests/golden; rc=$$?; [ $$rc -eq 5 ] || exit $$rc

evals: ## Agent evaluation suite
	$(UV) pytest backend/tests/evals; rc=$$?; [ $$rc -eq 5 ] || exit $$rc

# Postgres 17 from testcontainers (needs Docker), or DG_TEST_DATABASE_URL (a superuser URL) to
# reuse a running server. Includes the migration round trip and the schema snapshot check.
test-integration: ## Integration tests against a real Postgres 17
	$(UV) pytest backend/tests/integration -m integration

check: lint type arch test openapi-check test-integration ## Everything CI runs

openapi: ## Regenerate openapi/openapi.json (review the diff before committing)
	$(UV) python tools/export_openapi.py

openapi-check: ## Fail if openapi/openapi.json is stale or breaks the contract on main
	$(UV) python tools/export_openapi.py --check
	tools/openapi_breaking.sh $(OPENAPI_BASE)

OPENAPI_BASE ?= origin/main

# ---------------------------------------------------------------- dev database (M0.3)
COMPOSE := docker compose -f infra/compose.yaml --profile dev
SECRETS := infra/.secrets
DG_DEV_PG_PORT ?= 5432
dev_url = postgresql://$(1):$$(cat $(SECRETS)/$(1)_password)@127.0.0.1:$(DG_DEV_PG_PORT)/dollarguru

dev-secrets: ## Generate random dev database passwords (once) into infra/.secrets/
	@mkdir -p $(SECRETS)
	@chmod 700 $(SECRETS)
	@for s in postgres dg_owner dg_app dg_dispatcher dg_auth dg_fx dg_queue dg_ops dg_jobctl; do \
		test -s $(SECRETS)/$${s}_password || openssl rand -hex 24 > $(SECRETS)/$${s}_password; \
	done

dev: dev-secrets ## Compose up (dev profile), migrate, load reference data and rulesets, seed Rivera
	DG_DEV_PG_PORT=$(DG_DEV_PG_PORT) $(COMPOSE) up -d --wait
	DG_DATABASE_URL_OWNER="$(call dev_url,dg_owner)" $(UV) alembic -c backend/alembic.ini upgrade head
	DG_DATABASE_URL_OWNER="$(call dev_url,dg_owner)" $(MAKE) --no-print-directory refdata
	$(UV) python seed/tools/check_rivera.py --dsn "$(call dev_url,dg_owner)" --skip-if-loaded
	@$(MAKE) --no-print-directory dev-env

dev-env: ## Print the dev database URLs (export them for the API and worker)
	@echo "DG_DATABASE_URL=$(call dev_url,dg_app)"
	@echo "DG_DATABASE_URL_OWNER=$(call dev_url,dg_owner)"
	@echo "DG_DATABASE_URL_DISPATCHER=$(call dev_url,dg_dispatcher)"
	@echo "DG_DATABASE_URL_AUTH=$(call dev_url,dg_auth)"
	@echo "DG_DATABASE_URL_FX=$(call dev_url,dg_fx)"
	@echo "DG_DATABASE_URL_QUEUE=$(call dev_url,dg_queue)"
	@echo "DG_DATABASE_URL_OPS=$(call dev_url,dg_ops)"
	@echo "DG_DATABASE_URL_JOBCTL=$(call dev_url,dg_jobctl)"

dev-down: ## Stop the dev database (keeps the volume)
	$(COMPOSE) down

migrate: ## Run Alembic migrations (needs DG_DATABASE_URL_OWNER, the dg_owner role)
	$(UV) alembic -c backend/alembic.ini upgrade head

refdata: ## Load reference data and new ruleset versions (needs DG_DATABASE_URL_OWNER); idempotent
	$(UV) python -m dollarguru.entrypoints.refdata load
	$(UV) python -m dollarguru.entrypoints.refdata rulesets

schema: ## Regenerate docs/schema/current.sql from the database at DG_DATABASE_URL_OWNER
	$(UV) python tools/schema_snapshot.py --url "$$DG_DATABASE_URL_OWNER"

schema-check: ## Fail if docs/schema/current.sql is stale
	$(UV) python tools/schema_snapshot.py --url "$$DG_DATABASE_URL_OWNER" --check
