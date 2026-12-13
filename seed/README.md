# seed/

Synthetic data for dev and tests. Nothing here is real: people, institutions,
merchants, securities, addresses and amounts are invented.

| File | What it is | Milestone |
|---|---|---|
| `rivera_household.yaml` | The Rivera household (Ottawa, ON): Alex, Sam and Maya (9). Reproduces the numbers on the 27 PRD v2.1 mockups as of Sat Dec 12, 2026, 9:41 am | now |
| `tools/check_rivera.py` | Stopgap checker until the M0.3 loader and pytest suite exist | now |

## Using the fixture

```sh
python seed/tools/check_rivera.py -v                   # structure + 52 arithmetic expectations
python seed/tools/check_rivera.py --dsn postgresql://dg_owner:…@localhost/dollarguru   # also load into a migrated DB (after `make refdata`)
```

## How the file is laid out

- **System reference data** (currencies, the category taxonomy, real institutions and merchants) is not in this fixture: it lives in `backend/src/dollarguru/refdata/` (M0.5) and must be loaded first (`make dev` does it). Transactions use system category keys. The fixture's `platform` section keeps only its fictional institutions and merchants.
- **Phase 0–1 sections** (`platform`, `household`, `users`, `persons`, `memberships`, `consents`, `connections`, `accounts`, `transactions`, `transfer_links`, `rules`) map one-to-one to tables in `docs/schema/001_core.sql`. The checker loads them into Postgres.
- **`later_phase`** holds entities from `docs/01-domain-model.md` that have no table yet (holdings, GICs, properties, liabilities, budgets, recurring series, goals, contribution room, tax, documents). Each notes the milestone that builds it.
- **`expectations`** lists every number on the mockups. `check: arithmetic` values are recomputed from the fixture by the checker. `check: engine` values are targets for the engine milestone named on the row. Where the mockup is internally inconsistent, the row carries `prd_shows` and a `note`, and `value` is the consistent number.

## Rules

- Money is a decimal string ("8420.00"), negative = money out of the account. Never parse it as a float.
- Ids are `uuid5(meta.id_namespace, "<section>:<key>")`, stable across runs.
- Statutory numbers (TFSA limit, CESG rate, deadlines) belong in `rulesets/`; the fixture stores only CRA-issued room figures and the household's own transactions.
- Transaction history is complete from 2026-11-01. From 2026-12-06 the cash and card ledgers reconcile to the balance observations; the checker enforces this.
