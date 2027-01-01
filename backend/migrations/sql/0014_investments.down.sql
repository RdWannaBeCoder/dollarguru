-- Undo 0014_investments. Confirmed types are forgotten, and with them the open questions.
ALTER TABLE account DROP COLUMN type_confirmed_at;
DROP POLICY ops_read ON sync_run;
REVOKE SELECT (started_at, adapter_version, product_results) ON sync_run FROM dg_ops;
ALTER TABLE sync_run DROP COLUMN product_results;
-- The old index allows one active consent per kind: only the newest file's stays active.
ALTER TABLE consent NO FORCE ROW LEVEL SECURITY;
UPDATE consent c SET revoked_at = now()
WHERE c.kind = 'llm_document_extraction' AND c.revoked_at IS NULL AND EXISTS (
  SELECT 1 FROM consent n WHERE n.household_id = c.household_id AND n.kind = c.kind
    AND n.person_id IS NOT DISTINCT FROM c.person_id AND n.revoked_at IS NULL
    AND (n.granted_at, n.id) > (c.granted_at, c.id));
ALTER TABLE consent FORCE ROW LEVEL SECURITY;
DROP INDEX consent_one_active;
CREATE UNIQUE INDEX consent_one_active ON consent (household_id, person_id, kind)
  NULLS NOT DISTINCT WHERE revoked_at IS NULL;
-- The owner is subject to RLS here (FORCE) and has no household set.
ALTER TABLE data_quality_finding NO FORCE ROW LEVEL SECURITY;
DELETE FROM data_quality_finding WHERE check_kind = 'unmapped_subtype';
ALTER TABLE data_quality_finding FORCE ROW LEVEL SECURITY;
ALTER TABLE data_quality_finding DROP CONSTRAINT data_quality_finding_check_kind_check;
ALTER TABLE data_quality_finding ADD CONSTRAINT data_quality_finding_check_kind_check
  CHECK (check_kind IN ('inverted_sign', 'currency_mismatch', 'stale_liability',
                        'missing_balance'));
