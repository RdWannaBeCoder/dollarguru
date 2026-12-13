# DollarGuru

AI-powered personal finance intelligence for Canadian households: accounts, budgets, subscriptions, investments, GICs, property, registered plans, Canadian tax and Guru, a proactive AI agent. iOS first.

- Product requirements: [`docs/prd/DollarGuru PRD v2.2.pdf`](docs/prd/DollarGuru%20PRD%20v2.2.pdf)
- Engineering design: start at [`docs/00-overview.md`](docs/00-overview.md)
- Claude Code instructions: [`CLAUDE.md`](CLAUDE.md)
- Docs index: [`docs/README.md`](docs/README.md)

Status: M0.1 (repo and tooling) in progress. See [`CHANGELOG.md`](CHANGELOG.md) and `docs/07-phase-plan.md`.

## Getting started

Needs only [`uv`](https://docs.astral.sh/uv/) (it installs Python 3.14 itself) and `make`.

```sh
make setup   # locked toolchain + git hooks
make check   # lint, types, architecture rules, tests: exactly what CI runs
make help    # every target
```

DollarGuru is read-only by design: it never moves money or places trades (INV-10).
`make arch` enforces that with `tools/check_money_movement.py`; its rules live in
`tools/money_movement_denylist.toml` and change only through a reviewed PR.
