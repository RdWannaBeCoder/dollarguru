# Rulesets

Versioned rule data per jurisdiction and tax year (`ca/2026/*.yaml`), each value with a source
citation. Every statutory limit, rate and deadline lives here, never in code (CLAUDE.md rule 8;
a test greps `src/` for the distinctive amounts). Format and loader: `docs/specs/M0.5.md` §4.6.

## Format

A folder `<jurisdiction>/<tax year>/` holds `meta.yaml` and data files.

```yaml
# meta.yaml
jurisdiction: CA
tax_year: 2026
version: "2026.1"        # bump whenever any file in the folder changes
effective_from: 2026-01-01
status: complete         # or partial (values CRA has not published yet are absent)
```

```yaml
# a data file
sources:
  cra_limits: {url: https://www.canada.ca/…, title: "Page title (modified YYYY-MM-DD)", retrieved: 2026-12-13}
tfsa:
  annual_limit: {value: "7000.00", unit: cad, source: cra_limits, note: optional}
```

- Every leaf is `{value, unit, source, note?}`; `source` names an entry of the same file's
  `sources:`, and every source URL is on an official domain (`canada.ca`, `ontario.ca`,
  `laws-lois.justice.gc.ca`).
- Units: `cad` (decimal string, 2 places), `cad_by_year` (year → `cad`), `rate` (decimal string,
  e.g. `"0.18"`), `date`, `dates`, `years`. Never a float.
- Where CRA has not yet published a date for the year, the value follows the statutory rule shown
  on the cited page and the `note` says so.

## Lifecycle

1. Edit or add a folder; bump `version` in `meta.yaml`.
2. `make refdata` (or `python -m dollarguru.entrypoints.refdata rulesets`) stores each new
   version in `rule_set_version` with its content hash. A stored version is never edited: the
   same version with different content is refused.
3. Golden tests (`backend/tests/golden/`) must pass, then
   `python -m dollarguru.entrypoints.refdata activate-ruleset CA 2026 2026.1` makes it the version
   engines receive (`contexts/tax/application/rulesets.active_ca`).
