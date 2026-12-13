# DollarGuru

AI-powered personal finance intelligence for Canadian households: accounts, budgets, subscriptions, investments, GICs, property, registered plans, Canadian tax and Guru, a proactive AI agent. iOS first.

- Product requirements: [`docs/prd/DollarGuru PRD v2.2.pdf`](docs/prd/DollarGuru%20PRD%20v2.2.pdf)
- Engineering design: start at [`docs/00-overview.md`](docs/00-overview.md)
- Claude Code instructions: [`CLAUDE.md`](CLAUDE.md)
- Docs index: [`docs/README.md`](docs/README.md)

Status: Phase 0. M0.1 (tooling), M0.2 (core primitives) and M0.3 (database baseline) are built. See [`CHANGELOG.md`](CHANGELOG.md) and `docs/07-phase-plan.md`.

## Getting started

Needs [`uv`](https://docs.astral.sh/uv/) (it installs Python 3.14 itself), `make`, and Docker
for the database and the integration tests.

```sh
make setup   # locked toolchain + git hooks
make check   # lint, types, architecture rules, unit + integration tests: exactly what CI runs
make dev     # Postgres 17 in Compose, migrations, synthetic Rivera household; prints the dev URLs
make help    # every target
```

The database enforces household isolation with row-level security: the app connects as
`dg_app`, which cannot bypass it. See `docs/specs/M0.3.md` and `docs/schema/current.sql`.

## Web console and operator's manual

The web console (`/console` on the API's origin) is where you manage the household from a desk
and where operators watch the system: health, jobs (with Retry and Cancel) and the system audit
chain. Sign-in is Sign in with Apple, then passkeys. **Operator's manual:
[`docs/runbooks/console.md`](docs/runbooks/console.md)**: configuration, signing in, every page,
how to make someone an operator (`cli operator grant`, owner role only), what each health panel
means and what to do when it is not green.

DollarGuru is read-only by design: it never moves money or places trades (INV-10).
`make arch` enforces that with `tools/check_money_movement.py`; its rules live in
`tools/money_movement_denylist.toml` and change only through a reviewed PR.
