-- DollarGuru database roles (docs/specs/M0.3.md §4.1). Run once per cluster by an admin.
-- Passwords come from the session settings dg.owner_password, dg.app_password,
-- dg.dispatcher_password, dg.auth_password, dg.fx_password and dg.queue_password (set them with
-- SET before running this file); they are never stored
-- in the repo. Re-running is safe: existing roles get their password and attributes reset.
-- No role has BYPASSRLS; cross-household readers get narrow policies instead.
DO $$
DECLARE
  r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES
      ('dg_owner',      current_setting('dg.owner_password')),
      ('dg_app',        current_setting('dg.app_password')),
      ('dg_dispatcher', current_setting('dg.dispatcher_password')),
      ('dg_auth',       current_setting('dg.auth_password')),
      ('dg_fx',         current_setting('dg.fx_password')),          -- M0.5: writes fx_rate only
      ('dg_queue',      current_setting('dg.queue_password'))) AS v(name, pw)  -- M0.5: job queue
  LOOP
    IF r.pw IS NULL OR length(r.pw) < 12 THEN
      RAISE EXCEPTION 'password for % must be at least 12 characters', r.name;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r.name) THEN
      EXECUTE format('CREATE ROLE %I LOGIN', r.name);
    END IF;
    EXECUTE format('ALTER ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L',
                   r.name, r.pw);
  END LOOP;
END $$;

-- Bound the damage of a runaway query or a forgotten open transaction in the app.
ALTER ROLE dg_app SET statement_timeout = '30s';
ALTER ROLE dg_app SET idle_in_transaction_session_timeout = '60s';
ALTER ROLE dg_dispatcher SET statement_timeout = '30s';
-- dg_auth (M0.4) only runs single-row lookups on the sign-in path.
ALTER ROLE dg_auth SET statement_timeout = '5s';
ALTER ROLE dg_auth SET idle_in_transaction_session_timeout = '10s';
ALTER ROLE dg_fx SET statement_timeout = '30s';
ALTER ROLE dg_queue SET statement_timeout = '30s';
