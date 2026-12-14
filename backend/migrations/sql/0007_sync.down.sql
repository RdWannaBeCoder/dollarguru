-- Reverses 0007_sync.up.sql.
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['household','person','membership','account','account_ownership',
                           'consent','currency','institution','category','fx_rate'] LOOP
    EXECUTE format('DROP TRIGGER sync_log ON %I', t);
  END LOOP;
END $$;
DROP FUNCTION sync_log();
DROP FUNCTION sync_rotate_epoch();
DROP TABLE sync_epoch;
DROP TABLE sync_change;
