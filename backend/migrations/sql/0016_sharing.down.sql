-- Reverses 0016_sharing.up.sql. The version before it stores an account's level and hides
-- nothing, so this refuses while a household has two people who sign in.
ALTER TABLE membership NO FORCE ROW LEVEL SECURITY;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM membership GROUP BY household_id HAVING count(*) > 1) THEN
    RAISE EXCEPTION '0016_sharing cannot be undone while two people sign in to a household: '
      'the version before it shows private accounts to everyone';
  END IF;
END $$;
ALTER TABLE membership FORCE ROW LEVEL SECURITY;

DROP POLICY person_view ON account;
DROP POLICY person_view ON account_ownership;
DROP POLICY person_view ON provider_account_link;
DROP POLICY person_view ON balance_observation;
DROP POLICY person_view ON link_suggestion;
DROP POLICY person_view ON txn;
DROP POLICY person_view ON data_quality_finding;
DROP POLICY person_view ON txn_annotation;
DROP POLICY person_view ON txn_split;
DROP POLICY person_view ON txn_enrichment;
DROP POLICY person_view ON budget_pick;
DROP POLICY person_view ON txn_duplicate_review;
DROP POLICY person_view ON transfer_link;
DROP POLICY person_view ON ledger_edit;
DROP POLICY person_view ON connection;
DROP POLICY person_view ON sync_run;
DROP POLICY person_view ON raw_record;
DROP POLICY person_view ON email_route;
DROP POLICY person_view ON import_batch;
DROP POLICY person_view ON document;
DROP POLICY person_view ON extraction;
DROP POLICY person_view ON link_session;
DROP POLICY person_view ON rule;
DROP POLICY person_view ON consent;
DROP POLICY person_view ON category_suggestion;
DROP POLICY person_view ON sync_change;

CREATE OR REPLACE FUNCTION sync_log() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
  hh_col text := TG_ARGV[1];
  key_cols text[] := TG_ARGV[2:];
  r jsonb;
  k jsonb;
  prev jsonb := NULL;
BEGIN
  FOREACH r IN ARRAY CASE TG_OP
      WHEN 'INSERT' THEN ARRAY[to_jsonb(NEW)]
      WHEN 'DELETE' THEN ARRAY[to_jsonb(OLD)]
      ELSE ARRAY[to_jsonb(OLD), to_jsonb(NEW)] END LOOP
    SELECT jsonb_object_agg(c, r -> c) INTO k FROM unnest(key_cols) AS c;
    -- An update that keeps the key logs it once.
    IF prev IS NULL OR k <> prev THEN
      INSERT INTO sync_change (household_id, entity, entity_key)
      VALUES (CASE WHEN hh_col = '' THEN NULL ELSE (r ->> hh_col)::uuid END, TG_ARGV[0], k);
    END IF;
    prev := k;
  END LOOP;
  RETURN NULL;
END $$;
TRUNCATE sync_change;
SELECT sync_rotate_epoch();
ALTER TABLE sync_change DROP COLUMN account_id, DROP COLUMN other_account_id,
  DROP COLUMN connection_id, DROP COLUMN person_id;

-- With one person signing in, the same file is in there once.
DROP INDEX document_content;
CREATE UNIQUE INDEX document_content ON document (household_id, content_hmac)
  WHERE deleted_at IS NULL;

DROP TRIGGER person_login_changed ON person;
DROP TRIGGER ownership_changed ON account_ownership;
DROP TRIGGER account_level_derived ON account;
DROP FUNCTION app_new_account_level(uuid),
  app_unmatchable_accounts(uuid), app_file_route(uuid, uuid), app_next_import_seq(uuid),
  app_import_stands(uuid), app_blob_shared(text, uuid),
  app_import_out_of_sight(uuid), app_edit_out_of_sight(uuid),
  app_linked_out_of_sight(uuid[]), app_guarded_connections(), app_hidden_connections(),
  app_closed_accounts(), app_hidden_accounts(), accounts_closed_to(uuid, visibility[]),
  app_person(), person_login_changed(), ownership_changed(),
  account_sharing_changed(uuid), account_level_derived(), account_level(uuid),
  consent_is_personal(text), app_theirs_alone(uuid), app_full_view();

ALTER TABLE rule DROP COLUMN person_id;
ALTER TABLE household DROP COLUMN sharing_epoch;
ALTER TABLE account_ownership DROP COLUMN visibility;

-- Balance only becomes Private, never Shared.
ALTER TYPE visibility RENAME TO visibility_0016;
CREATE TYPE visibility AS ENUM ('shared', 'private');
ALTER TABLE account
  ALTER COLUMN visibility DROP DEFAULT,
  ALTER COLUMN visibility TYPE visibility
    USING (CASE visibility::text WHEN 'shared' THEN 'shared' ELSE 'private' END)::visibility,
  ALTER COLUMN visibility SET DEFAULT 'shared';
DROP TYPE visibility_0016;
