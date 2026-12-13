# Changelog

## Unreleased

### Added
- `seed/rivera_household.yaml`: synthetic Rivera household fixture that reproduces the PRD v2.1 mockup numbers, with an `expectations` list (arithmetic vs engine-derived) and notes where the mockups disagree with each other or with 2027 CRA limits.
- `seed/tools/check_rivera.py`: checks the fixture's structure and arithmetic and, with `--dsn`, loads it into Postgres using `docs/schema/001_core.sql`.
