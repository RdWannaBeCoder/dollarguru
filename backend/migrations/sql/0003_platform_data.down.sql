-- Reverses 0003_platform_data.up.sql.
REVOKE ALL ON fx_rate, currency FROM dg_fx;
REVOKE USAGE ON SCHEMA public FROM dg_fx;

DROP INDEX IF EXISTS category_system_key;
ALTER TABLE category DROP CONSTRAINT category_key_format, DROP CONSTRAINT category_system_has_key,
  DROP COLUMN key;
ALTER TABLE merchant DROP CONSTRAINT merchant_country_format, DROP CONSTRAINT merchant_key_format,
  DROP CONSTRAINT merchant_key_unique, DROP COLUMN country, DROP COLUMN key;
ALTER TABLE institution DROP CONSTRAINT institution_meta_object,
  DROP CONSTRAINT institution_routing_valid, DROP CONSTRAINT institution_country_format,
  DROP CONSTRAINT institution_kind_valid, DROP CONSTRAINT institution_key_format,
  DROP CONSTRAINT institution_key_unique, DROP COLUMN website, DROP COLUMN key;
ALTER TABLE fx_rate DROP COLUMN source_ref;
ALTER TABLE currency DROP CONSTRAINT currency_code_format, DROP COLUMN name;

DROP FUNCTION institution_routing_ok(jsonb);
DROP FUNCTION refdata_key_ok(text);
