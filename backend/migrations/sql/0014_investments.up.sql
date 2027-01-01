-- Bank investment accounts (docs/specs/M1.4.md §5).

-- "We don't recognise this account type": the provider's type is not in our mapping table.
ALTER TABLE data_quality_finding DROP CONSTRAINT data_quality_finding_check_kind_check;
ALTER TABLE data_quality_finding ADD CONSTRAINT data_quality_finding_check_kind_check
  CHECK (check_kind IN ('inverted_sign', 'currency_mismatch', 'stale_liability',
                        'missing_balance', 'unmapped_subtype'));

-- How each optional provider call of a run answered: 'OK' or the provider's code. Ops > Sync shows
-- them without household, bank or account.
ALTER TABLE sync_run ADD COLUMN product_results jsonb,
  ADD CONSTRAINT sync_run_product_results_object
    CHECK (product_results IS NULL OR jsonb_typeof(product_results) = 'object');
GRANT SELECT (started_at, adapter_version, product_results) ON sync_run TO dg_ops;
CREATE POLICY ops_read ON sync_run FOR SELECT TO dg_ops USING (product_results IS NOT NULL);

-- One active consent per person and kind, except that reading a statement with Claude is agreed to
-- per file: the second file in a household failed on this index (M1.2).
DROP INDEX consent_one_active;
CREATE UNIQUE INDEX consent_one_active
  ON consent (household_id, person_id, kind, (scope ->> 'document_id'))
  NULLS NOT DISTINCT WHERE revoked_at IS NULL;

-- When a person confirmed or changed the account's type or plan: no guess to confirm after that.
ALTER TABLE account ADD COLUMN type_confirmed_at timestamptz;
