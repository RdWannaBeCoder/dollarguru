-- Reverses 0005_console.up.sql.
DROP FUNCTION IF EXISTS ops_retry_job(bigint, text);
DROP FUNCTION IF EXISTS ops_cancel_job(bigint, text);
DO $$ BEGIN
  IF to_regclass('public.ops_run') IS NOT NULL THEN
    EXECUTE 'REVOKE ALL ON ops_run FROM dg_ops';
  END IF;
END $$;
REVOKE ALL ON fx_rate FROM dg_ops;
REVOKE ALL ON procrastinate_jobs, procrastinate_events, procrastinate_workers,
  procrastinate_periodic_defers FROM dg_ops;
DROP POLICY IF EXISTS ops_read ON outbox_event;
REVOKE ALL ON outbox_event FROM dg_ops;
DROP POLICY IF EXISTS ops_system_only ON audit_log;
DROP POLICY IF EXISTS ops_read ON audit_log;
REVOKE ALL ON audit_log FROM dg_ops;
REVOKE ALL ON alembic_version FROM dg_ops;
REVOKE USAGE ON SCHEMA public FROM dg_ops;

REVOKE UPDATE (step_up_at, passkey_at) ON auth_session FROM dg_app;
ALTER TABLE auth_session DROP CONSTRAINT IF EXISTS auth_session_passkey_console;
ALTER TABLE auth_session DROP COLUMN IF EXISTS passkey_at;

DROP TABLE IF EXISTS operator_grant;
