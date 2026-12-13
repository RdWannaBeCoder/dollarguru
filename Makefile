# DollarGuru developer commands. `make check` runs exactly what CI runs.
.DEFAULT_GOAL := help
SHELL := bash
UV := uv run --locked

.PHONY: help setup lint fmt type arch contracts test test-golden evals cov check openapi dev migrate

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

test: ## Unit, property and architecture tests; core/ and engines/ must stay at 100% coverage
	$(UV) pytest --ignore=backend/tests/golden --ignore=backend/tests/evals -m "not integration" \
		--cov=backend/src/dollarguru/engines --cov=backend/src/dollarguru/core --cov-report=term-missing --cov-fail-under=100

# pytest exits 5 when it collects nothing; an empty suite is fine until engines and the agent exist.
test-golden: ## Golden-vector accuracy tests
	$(UV) pytest backend/tests/golden; rc=$$?; [ $$rc -eq 5 ] || exit $$rc

evals: ## Agent evaluation suite
	$(UV) pytest backend/tests/evals; rc=$$?; [ $$rc -eq 5 ] || exit $$rc

check: lint type arch test ## Everything CI runs

openapi: ## Regenerate and diff openapi/openapi.json
	@echo "make openapi arrives with the API in M0.3/M0.4." && exit 1

dev: ## Compose up (dev profile) + seed Rivera
	@echo "make dev arrives with Postgres and Compose in M0.3." && exit 1

migrate: ## Run Alembic migrations
	@echo "make migrate arrives with Alembic in M0.3." && exit 1
