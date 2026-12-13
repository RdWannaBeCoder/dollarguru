-- 0003_platform_data (docs/specs/M0.5.md §3): stable keys for reference data, institution
-- checks, fx_rate provenance, and the dg_fx role's grants. Reference rows themselves are loaded
-- by `refdata load` (spec §4.4), not by this migration.

-- ───────────── key format shared by every reference table: lower-case words, dots between levels
CREATE FUNCTION refdata_key_ok(k text) RETURNS boolean LANGUAGE sql IMMUTABLE PARALLEL SAFE AS
  $$ SELECT k ~ '^[a-z0-9]+(_[a-z0-9]+)*(\.[a-z0-9]+(_[a-z0-9]+)*)*$' $$;

-- Adapters an institution may route to (docs/01 Connection.adapter). `wallet` is a per-person
-- connection, never an institution route (ADR-022).
CREATE FUNCTION institution_routing_ok(r jsonb) RETURNS boolean LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT jsonb_typeof(r) = 'array'
     AND NOT EXISTS (
       SELECT 1 FROM jsonb_array_elements(r) e
       WHERE jsonb_typeof(e) <> 'string'
          OR e #>> '{}' NOT IN ('plaid','flinks','snaptrade','questrade','wealthsimple','financekit','file','email'))
     AND jsonb_array_length(r) = (SELECT count(DISTINCT e) FROM jsonb_array_elements(r) e)
$$;

-- ───────────── currency (S4)
ALTER TABLE currency ADD COLUMN name TEXT NOT NULL DEFAULT '';
ALTER TABLE currency ALTER COLUMN name DROP DEFAULT;
ALTER TABLE currency ADD CONSTRAINT currency_code_format CHECK (code ~ '^[A-Z]{3}$');

-- ───────────── fx_rate provenance (S5). Rows from before this migration keep their source as ref.
ALTER TABLE fx_rate ADD COLUMN source_ref TEXT;
UPDATE fx_rate SET source_ref = source WHERE source_ref IS NULL;
ALTER TABLE fx_rate ALTER COLUMN source_ref SET NOT NULL;

-- ───────────── institution (S2). Existing rows get a placeholder key the loader never uses.
ALTER TABLE institution ADD COLUMN key TEXT, ADD COLUMN website TEXT;
UPDATE institution SET key = 'legacy_' || replace(id::text, '-', '') WHERE key IS NULL;
ALTER TABLE institution ALTER COLUMN key SET NOT NULL;
ALTER TABLE institution
  ADD CONSTRAINT institution_key_unique UNIQUE (key),
  ADD CONSTRAINT institution_key_format CHECK (refdata_key_ok(key)),
  ADD CONSTRAINT institution_kind_valid
    CHECK (kind IN ('bank','credit_union','brokerage','insurer','lender','government')),
  ADD CONSTRAINT institution_country_format CHECK (country ~ '^[A-Z]{2}$'),
  ADD CONSTRAINT institution_routing_valid CHECK (institution_routing_ok(routing)),
  ADD CONSTRAINT institution_meta_object CHECK (jsonb_typeof(meta) = 'object');

-- ───────────── merchant (S3). key is nullable: M1.8 may add learned merchants without one.
ALTER TABLE merchant ADD COLUMN key TEXT, ADD COLUMN country CHAR(2);
ALTER TABLE merchant
  ADD CONSTRAINT merchant_key_unique UNIQUE (key),
  ADD CONSTRAINT merchant_key_format CHECK (key IS NULL OR refdata_key_ok(key)),
  ADD CONSTRAINT merchant_country_format CHECK (country IS NULL OR country ~ '^[A-Z]{2}$');

-- ───────────── category (S1). System rows (household_id NULL) must have a key, unique among them.
ALTER TABLE category ADD COLUMN key TEXT;
-- category is RLS-forced; the owner sees system rows through policy category_system.
UPDATE category SET key = 'legacy_' || replace(id::text, '-', '') WHERE household_id IS NULL AND key IS NULL;
ALTER TABLE category
  ADD CONSTRAINT category_system_has_key CHECK (household_id IS NOT NULL OR key IS NOT NULL),
  ADD CONSTRAINT category_key_format CHECK (key IS NULL OR refdata_key_ok(key));
CREATE UNIQUE INDEX category_system_key ON category (key) WHERE household_id IS NULL;

-- ───────────── grants (S6, spec §4.1). dg_fx writes daily rates and nothing else.
GRANT USAGE ON SCHEMA public TO dg_fx;
GRANT SELECT ON currency TO dg_fx;
GRANT SELECT, INSERT ON fx_rate TO dg_fx;
