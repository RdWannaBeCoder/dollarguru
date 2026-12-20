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

SHELL_SCRIPTS := $(wildcard infra/scripts/*.sh infra/hosts/*/*.sh infra/postgres/*.sh infra/postgres/init/*.sh)

lint: ## Ruff lint + format check, shellcheck on the host scripts
	$(UV) ruff check .
	$(UV) ruff format --check .
	$(UV) shellcheck -x -S warning $(SHELL_SCRIPTS)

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

# Postgres 19 from testcontainers (needs Docker), or DG_TEST_DATABASE_URL (a superuser URL) to
# reuse a running server. Includes the migration round trip and the schema snapshot check.
test-integration: ## Integration tests against a real Postgres 19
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
	@for s in postgres dg_owner dg_app dg_dispatcher dg_auth dg_fx dg_queue dg_ops dg_jobctl dg_backup \
		dg_cred dg_sched dg_compact; do \
		test -s $(SECRETS)/$${s}_password || openssl rand -hex 24 > $(SECRETS)/$${s}_password; \
	done
	@test -s $(SECRETS)/kek_v1 || openssl rand -base64 32 > $(SECRETS)/kek_v1

dev: dev-secrets ## Compose up (dev profile), migrate, load reference data and rulesets, seed Rivera
	DG_DEV_PG_PORT=$(DG_DEV_PG_PORT) $(COMPOSE) up -d --wait
	DG_DATABASE_URL_OWNER="$(call dev_url,dg_owner)" $(UV) alembic -c backend/alembic.ini upgrade head
	DG_DATABASE_URL_OWNER="$(call dev_url,dg_owner)" $(MAKE) --no-print-directory refdata
	$(UV) python seed/tools/check_rivera.py --dsn "$(call dev_url,dg_owner)" --skip-if-loaded \
		--linked-via-adapter
	DG_ENV=dev DG_KEK_V1_FILE=$(SECRETS)/kek_v1 DG_DATABASE_URL="$(call dev_url,dg_app)" \
		$(UV) python -m dollarguru.entrypoints.cli dev-sync >/dev/null
	@$(MAKE) --no-print-directory dev-env

dev-env: ## Print the dev database URLs (export them for the API and worker)
	@echo "DG_DATABASE_URL=$(call dev_url,dg_app)"
	@echo "DG_DATABASE_URL_OWNER=$(call dev_url,dg_owner)"
	@echo "DG_DATABASE_URL_DISPATCHER=$(call dev_url,dg_dispatcher)"
	@echo "DG_DATABASE_URL_AUTH=$(call dev_url,dg_auth)"
	@echo "DG_DATABASE_URL_FX=$(call dev_url,dg_fx)"
	@echo "DG_DATABASE_URL_QUEUE=$(call dev_url,dg_queue)"
	@echo "DG_DATABASE_URL_BACKUP=$(call dev_url,dg_backup)"
	@echo "DG_DATABASE_URL_OPS=$(call dev_url,dg_ops)"
	@echo "DG_DATABASE_URL_JOBCTL=$(call dev_url,dg_jobctl)"
	@echo "DG_DATABASE_URL_CRED=$(call dev_url,dg_cred)"
	@echo "DG_DATABASE_URL_SCHED=$(call dev_url,dg_sched)"
	@echo "DG_DATABASE_URL_COMPACT=$(call dev_url,dg_compact)"
	@echo "DG_KEK_V1_FILE=$(SECRETS)/kek_v1"
	@echo "DG_ADAPTER_OVERRIDES=plaid:fixture,flinks:fixture"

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

# ---------------------------------------------------------------- production host (M0.6)
# Every target runs the same on macOS and Linux; the host profile is HOST=<mac|macmini|vm>
# (remembered in .dg-host by host-setup). See docs/runbooks/README.md.
S := infra/scripts
HOST_OS := $(if $(filter Darwin,$(shell uname -s)),macos,linux)

.PHONY: host-setup host-disable host-wipe secrets-init secrets-import secrets-unlock secrets-set \
	secrets-list secrets-rotate prod-deploy prod-up prod-stop prod-rollback prod-logs ops-status \
	backup backup-copy backup-verify restore drill migrate-host-export migrate-host-import \
	images stack-test

host-setup: ## Prepare this machine (checks, folders, LaunchAgents/systemd units); HOST=<profile>
	infra/hosts/$(HOST_OS)/host-setup.sh
host-disable: ## Remove the LaunchAgents/systemd units (keeps data)
	infra/hosts/$(HOST_OS)/host-setup.sh --disable
host-wipe: ## Delete the stack and its data on this host (CONFIRM=wipe; backups kept)
	$(S)/prod.sh wipe
secrets-init: ## Create the vault and identity; prints the recovery kit ONCE
	$(S)/secrets.sh init
secrets-import: ## Store the vault identity from the recovery kit on this host
	$(S)/secrets.sh import
secrets-unlock: ## Decrypt the vault into the RAM-only volume again
	$(S)/secrets.sh unlock
secrets-set: ## Set one vault entry: make secrets-set NAME=heartbeat_stack_url (value prompted)
	$(S)/secrets.sh set $(NAME)
secrets-list: ## Vault entry names
	$(S)/secrets.sh list
secrets-rotate: ## Rotate a database role password: make secrets-rotate ROLE=dg_app
	$(S)/secrets.sh rotate-db-password $(ROLE)
prod-deploy: ## Build the images from this clean checkout and deploy; rolls back on failure
	$(S)/deploy.sh
prod-up: ## Unlock and start the deployed stack
	$(S)/prod.sh up
prod-stop: ## Stop the stack (secrets leave RAM)
	$(S)/prod.sh stop
prod-rollback: ## Go back to the previous images (schema downgraded first)
	$(S)/deploy.sh --rollback
prod-logs: ## Recent logs: make prod-logs [SVC=api]
	$(S)/prod.sh logs $(SVC)
ops-status: ## Containers and the last backup, drill, deploy and catch-up runs
	$(S)/prod.sh status
backup: ## Back up now (and copy offsite when configured)
	$(S)/backup.sh --tag manual
backup-copy: ## Offsite copy of the primary repository now
	$(S)/backup.sh copy
backup-verify: ## restic check of every repository (READ_DATA=5% to also read data)
	$(S)/backup.sh check $(if $(READ_DATA),--read-data $(READ_DATA))
restore: ## Replace prod with a backup: make restore SNAPSHOT=latest [FROM=offsite]
	$(S)/restore.sh --snapshot $(or $(SNAPSHOT),latest) --from $(or $(FROM),primary)
drill: ## Restore drill into an isolated project; records and alerts
	$(S)/drill.sh $(if $(FROM),--from $(FROM))
migrate-host-export: ## Old host: final backup and stop
	$(S)/migrate-host.sh export
migrate-host-import: ## New host: make migrate-host-import SOURCE_HOST=mac [FROM=offsite]
	$(S)/migrate-host.sh import --source-host $(SOURCE_HOST) --from $(or $(FROM),primary)
images: ## Build both images locally (what CI builds)
	docker build --target app -t dollarguru-app:local .
	docker build --target ops -t dollarguru-ops:local .
stack-test: ## End-to-end stack test (CI job `stack`): BUILD=local or IMAGE=/OPS_IMAGE=
	$(S)/e2e.sh
