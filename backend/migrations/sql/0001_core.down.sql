-- Reverses 0001_core.up.sql. Destroys all data: only for dev, tests and a failed first deploy.
DROP FUNCTION IF EXISTS audit_row_hash(audit_log);

DROP TABLE IF EXISTS
  outbox_delivery, outbox_event, audit_log, email_route, notification, insight, financial_event,
  balance_observation, rule, transfer_link, txn_split, txn_annotation, txn, merchant, category,
  provider_account_link, account_ownership, account, raw_record, sync_run, connection, institution,
  consent, membership, person, household, app_user, rule_set_version, fx_rate, currency CASCADE;

DROP FUNCTION IF EXISTS
  outbox_notify(), audit_log_guard(), audit_log_chain(), txn_split_sums_to_amount(),
  txn_split_category_check(), merchant_category_check(), category_parent_check(),
  app_user_id(), app_household();

DROP TYPE IF EXISTS
  email_route_status, email_route_kind, severity, category_group, txn_kind, conn_status, visibility,
  registered_plan, account_kind, member_role, data_source, certainty;

DO $$ BEGIN EXECUTE format('ALTER DATABASE %I RESET timezone', current_database()); END $$;
