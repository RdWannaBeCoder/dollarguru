-- 0010_plaid down: back to 0009_import.

DROP POLICY ops_run_purge ON ops_run;
DELETE FROM ops_run WHERE kind = 'purge';
ALTER TABLE ops_run DROP CONSTRAINT ops_run_kind_check,
  ADD CONSTRAINT ops_run_kind_check
    CHECK (kind IN ('backup', 'backup_copy', 'drill', 'deploy', 'catch_up'));

-- Rows a provider withdrew stay void, recorded as manual voids (the closest older reason).
UPDATE txn SET void_reason = 'manual_void' WHERE void_reason = 'provider_removed';
ALTER TABLE txn DROP CONSTRAINT txn_void_reason_check,
  ADD CONSTRAINT txn_void_reason_check CHECK (
    void_reason IS NULL OR void_reason IN ('import_undone', 'manual_void'));
UPDATE sync_run SET trigger = 'repair' WHERE trigger = 'link';
UPDATE sync_run SET trigger = 'manual' WHERE trigger = 'followup';
ALTER TABLE sync_run DROP CONSTRAINT sync_run_trigger_check,
  ADD CONSTRAINT sync_run_trigger_check
    CHECK (trigger IN ('scheduled', 'manual', 'app_open', 'repair', 'webhook', 'import'));
DELETE FROM raw_record WHERE kind = 'liability';
ALTER TABLE raw_record DROP CONSTRAINT raw_record_kind_known,
  ADD CONSTRAINT raw_record_kind_known CHECK (kind IN (
    'txn', 'balance', 'holding', 'activity', 'statement_line', 'email_alert', 'wallet_tap'));

ALTER TABLE provider_account_link DROP COLUMN role;

DROP INDEX connection_plaid_item;
ALTER TABLE connection DROP COLUMN provider_meta, DROP COLUMN provider_item_ref;

REVOKE ALL ON provider_quota FROM dg_app, dg_ops;
DROP TABLE provider_quota;
REVOKE ALL ON link_session FROM dg_app, dg_ops;
DROP TABLE link_session;
