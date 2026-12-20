-- 0009_import down: back to 0008_connectivity.

REVOKE SELECT (adapter) ON connection FROM dg_sched;
DROP INDEX connection_file_route;
REVOKE ALL ON document, extraction, import_batch, import_profile, llm_usage, intake_key FROM dg_app;

DROP INDEX balance_observation_latest;
DROP INDEX balance_observation_reported;
-- Keep only the latest manual observation per (account, as_of) so the old key fits again.
DELETE FROM balance_observation b USING balance_observation n
  WHERE b.source = 'manual' AND n.source = 'manual' AND b.account_id = n.account_id
    AND b.as_of = n.as_of AND (n.ingested_at, n.id) > (b.ingested_at, b.id);
DELETE FROM balance_observation WHERE voided_at IS NOT NULL;
ALTER TABLE balance_observation DROP COLUMN voided_at;
ALTER TABLE balance_observation DROP CONSTRAINT balance_observation_pkey,
  ADD CONSTRAINT balance_observation_pkey PRIMARY KEY (account_id, as_of, source),
  ADD CONSTRAINT balance_observation_id_key UNIQUE (id);

CREATE OR REPLACE VIEW txn_current WITH (security_invoker = true) AS
  SELECT t.* FROM txn t
  WHERE t.superseded_by IS NULL
    AND NOT EXISTS (SELECT 1 FROM txn_duplicate_review d
                    WHERE d.txn_id = t.id AND d.status IN ('pending', 'confirmed'));
-- A view's columns can't be dropped by CREATE OR REPLACE: rebuild it without the void columns.
DROP VIEW txn_current;
ALTER TABLE txn DROP CONSTRAINT txn_void_reason, DROP COLUMN void_reason, DROP COLUMN voided_at;
CREATE VIEW txn_current WITH (security_invoker = true) AS
  SELECT t.* FROM txn t
  WHERE t.superseded_by IS NULL
    AND NOT EXISTS (SELECT 1 FROM txn_duplicate_review d
                    WHERE d.txn_id = t.id AND d.status IN ('pending', 'confirmed'));
GRANT SELECT ON txn_current TO dg_app;

DELETE FROM consent WHERE kind = 'llm_document_extraction';
ALTER TABLE consent DROP CONSTRAINT consent_kind_known,
  ADD CONSTRAINT consent_kind_known CHECK (kind IN (
    'account_access', 'ai_access', 'ai_memory', 'email_ingest', 'advisor_share'));

UPDATE sync_run SET trigger = 'manual' WHERE trigger = 'import';
ALTER TABLE sync_run DROP CONSTRAINT sync_run_trigger_check,
  ADD CONSTRAINT sync_run_trigger_check
    CHECK (trigger IN ('scheduled', 'manual', 'app_open', 'repair', 'webhook'));

DROP INDEX raw_record_import_batch;
ALTER TABLE raw_record DROP COLUMN import_batch_id;
DROP TABLE intake_key;

DROP INDEX provider_account_link_number;
ALTER TABLE provider_account_link DROP COLUMN account_number_hmac;

DROP TABLE import_batch;
DROP TABLE import_profile;
DROP TABLE extraction;
DROP TABLE llm_usage;
DROP TABLE document;
