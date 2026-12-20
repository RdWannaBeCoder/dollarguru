-- Reverses 0008_connectivity.up.sql. Data written by M1.1 (keys, credentials, reviews, findings,
-- suggestions, notices) is dropped; raw records, transactions and balances stay.
DROP TRIGGER sync_log ON link_suggestion;
DROP TRIGGER sync_log ON data_quality_finding;
DROP TRIGGER sync_log ON txn_duplicate_review;
DROP TRIGGER sync_log ON balance_observation;
DROP TRIGGER sync_log ON txn;
DROP TRIGGER sync_log ON sync_run;
DROP TRIGGER sync_log ON provider_account_link;
DROP TRIGGER sync_log ON connection;
DROP TRIGGER sync_log ON institution_notice;
DELETE FROM sync_change WHERE entity IN ('link_suggestion', 'data_quality_finding',
  'txn_duplicate_review', 'balance_observation', 'txn', 'sync_run', 'provider_account_link',
  'connection', 'institution_notice');

DROP POLICY sync_change_compact_delete ON sync_change;
DROP POLICY sync_change_compact ON sync_change;
REVOKE ALL ON sync_change, sync_epoch FROM dg_compact;
REVOKE SELECT (compacted_below) ON sync_epoch FROM dg_ops;
REVOKE SELECT (id, name) ON institution FROM dg_ops;
ALTER TABLE sync_epoch DROP COLUMN compacted_below;
REVOKE USAGE ON SCHEMA public FROM dg_compact;

DROP POLICY sched_due ON connection;
REVOKE ALL ON connection FROM dg_sched;
REVOKE USAGE ON SCHEMA public FROM dg_sched;

REVOKE ALL ON FUNCTION app_household() FROM dg_cred;
REVOKE USAGE ON SCHEMA public FROM dg_cred;

DROP FUNCTION money_doc(bigint, char);
DROP FUNCTION ops_end_notice(uuid, text);
DROP FUNCTION ops_post_notice(uuid, severity, text, text, text);
DROP TABLE institution_notice;
DROP TABLE link_suggestion;
DROP TABLE data_quality_finding;
DROP VIEW txn_current;
DROP TABLE txn_duplicate_review;

ALTER TABLE balance_observation DROP CONSTRAINT balance_observation_id_key, DROP COLUMN id;
DROP INDEX txn_household_dedupe;
DROP INDEX txn_account_posted;
ALTER TABLE txn DROP CONSTRAINT txn_connection_fkey, DROP COLUMN connection_id;

DROP INDEX raw_record_connection_received;
ALTER TABLE raw_record DROP CONSTRAINT raw_record_kind_known, DROP COLUMN key_version;

DROP INDEX provider_account_link_account;
ALTER TABLE provider_account_link DROP COLUMN unlinked_at, DROP COLUMN invert_amounts,
  DROP COLUMN history_from, DROP COLUMN name;

DROP INDEX sync_run_connection_started;
ALTER TABLE sync_run DROP CONSTRAINT sync_run_counts_object, DROP CONSTRAINT sync_run_outcome_known,
  DROP COLUMN adapter_version, DROP COLUMN error_code, DROP COLUMN trigger;

DROP INDEX connection_due;
ALTER TABLE connection DROP CONSTRAINT connection_error_code_known, DROP CONSTRAINT connection_adapter_known,
  DROP COLUMN next_sync_at, DROP COLUMN failure_count, DROP COLUMN first_failure_at,
  DROP COLUMN status_since, DROP COLUMN display_name;

DROP TABLE connection_credential;
DROP TABLE data_key;
