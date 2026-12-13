# System reference data

`currencies.yaml`, `institutions.yaml`, `categories.yaml`, `merchants.yaml`: the rows every
household shares. Loaded by `make refdata` (`python -m dollarguru.entrypoints.refdata load`) as
the owner role, after migrations, on every deploy. See `docs/specs/M0.5.md` §4.4–4.5.

- Ids are `uuid5(REFDATA_NAMESPACE, "<kind>:<key>")`, identical on every host. Refer to rows by
  `key` in code, rules and fixtures.
- The loader upserts and never deletes. To drop a key, move it to the file's `retired:` list: a
  retired category is archived; institutions and merchants keep their row.
- Institution `routing` is our ordered adapter preference: changing a provider is a data change.
- Names and websites only; no logos or brand assets. Merchant aliases are our own descriptor
  patterns.
