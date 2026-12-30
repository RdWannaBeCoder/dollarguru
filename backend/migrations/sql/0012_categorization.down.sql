-- 0012_categorization down: back to 0011_link_diagnostics.
--
-- Annotation versions and splits stay (the old schema allows them). The activity log, what the
-- wording said, Claude's cache and every link that is not in force are lost.
--
-- The owner is bound by row-level security too (FORCE), so a plain DELETE here would see no rows
-- and the old constraints would then fail on them. Lift FORCE only for these deletes.
REVOKE ALL ON ledger_edit, txn_enrichment, category_suggestion FROM dg_app;
DROP INDEX txn_household_day;

ALTER TABLE account DROP COLUMN ai_excluded;
DROP TABLE category_suggestion;

ALTER TABLE llm_usage NO FORCE ROW LEVEL SECURITY;
DELETE FROM llm_usage WHERE purpose = 'categorization';
ALTER TABLE llm_usage FORCE ROW LEVEL SECURITY;
ALTER TABLE llm_usage DROP CONSTRAINT llm_usage_purpose_check,
  ADD CONSTRAINT llm_usage_purpose_check CHECK (purpose IN ('statement_extraction'));

ALTER TABLE consent NO FORCE ROW LEVEL SECURITY;
DELETE FROM consent WHERE kind = 'llm_categorization';
ALTER TABLE consent FORCE ROW LEVEL SECURITY;
ALTER TABLE consent DROP CONSTRAINT consent_kind_known,
  ADD CONSTRAINT consent_kind_known CHECK (kind IN (
    'account_access', 'ai_access', 'ai_memory', 'email_ingest', 'advisor_share',
    'llm_document_extraction'));

DROP INDEX rule_order;
ALTER TABLE rule NO FORCE ROW LEVEL SECURITY;
DELETE FROM rule WHERE status = 'dismissed';
ALTER TABLE rule FORCE ROW LEVEL SECURITY;
ALTER TABLE rule DROP CONSTRAINT rule_status_check,
  ADD CONSTRAINT rule_status_check CHECK (status IN ('proposed', 'active', 'disabled')),
  DROP COLUMN name, DROP COLUMN created_by, DROP COLUMN created_at, DROP COLUMN updated_at;

DROP INDEX transfer_link_in;
DROP INDEX transfer_link_pair;
DROP INDEX transfer_link_in_linked;
DROP INDEX transfer_link_out_linked;
ALTER TABLE transfer_link NO FORCE ROW LEVEL SECURITY;
DELETE FROM transfer_link WHERE status <> 'linked';
ALTER TABLE transfer_link FORCE ROW LEVEL SECURITY;
ALTER TABLE transfer_link
  DROP COLUMN status, DROP COLUMN engine_version, DROP COLUMN fx_rate,
  DROP COLUMN decided_by, DROP COLUMN decided_at, DROP COLUMN created_at,
  ADD CONSTRAINT transfer_link_out_txn_id_key UNIQUE (out_txn_id),
  ADD CONSTRAINT transfer_link_in_txn_id_key UNIQUE (in_txn_id);

DROP TABLE txn_enrichment;
ALTER TABLE txn_annotation
  DROP COLUMN step, DROP COLUMN reason, DROP COLUMN needs_review, DROP COLUMN engine_version,
  DROP COLUMN inputs_hash, DROP COLUMN edit_id;
DROP TABLE ledger_edit;
