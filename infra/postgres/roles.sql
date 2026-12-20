-- DollarGuru database roles (docs/specs/M0.3.md §4.1). Run once per cluster by an admin.
-- Passwords come from the session settings dg.owner_password, dg.app_password,
-- dg.dispatcher_password, dg.auth_password, dg.fx_password, dg.queue_password,
-- dg.backup_password, dg.ops_password, dg.jobctl_password, dg.cred_password, dg.sched_password
-- and dg.compact_password (set them with SET before running this file); they are never stored
-- in the repo. Re-running is safe: existing roles get their password and attributes reset.
-- No role has BYPASSRLS except dg_backup (below); cross-household readers get narrow policies.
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
      ('dg_queue',      current_setting('dg.queue_password')),          -- M0.5: job queue
      ('dg_backup',     current_setting('dg.backup_password')),         -- M0.6: backups
      ('dg_ops',        current_setting('dg.ops_password')),            -- M0.8: console ops reads
      ('dg_jobctl',     current_setting('dg.jobctl_password')),         -- M0.8: job retry/cancel
      ('dg_cred',       current_setting('dg.cred_password')),           -- M1.1: connection credentials
      ('dg_sched',      current_setting('dg.sched_password')),          -- M1.1: due connections
      ('dg_compact',    current_setting('dg.compact_password'))) AS v(name, pw)  -- M1.1: sync log cleanup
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
-- dg_ops (M0.8) only reads system health for the console's operator pages, never writes.
ALTER ROLE dg_ops SET default_transaction_read_only = on;
ALTER ROLE dg_ops SET statement_timeout = '5s';
ALTER ROLE dg_ops SET idle_in_transaction_session_timeout = '10s';
-- dg_jobctl (M0.8) can only call ops_retry_job / ops_cancel_job.
ALTER ROLE dg_jobctl SET statement_timeout = '5s';
ALTER ROLE dg_jobctl SET idle_in_transaction_session_timeout = '10s';
-- M1.1 (docs/specs/M1.1.md §3.3, §3.11, §3.12): three narrow roles. dg_cred reads and writes
-- connection credentials only, under household RLS. dg_sched only reads which connections are due.
-- dg_compact only deletes old /v1/sync log rows and moves the horizon.
ALTER ROLE dg_cred SET statement_timeout = '5s';
ALTER ROLE dg_cred SET idle_in_transaction_session_timeout = '10s';
ALTER ROLE dg_sched SET default_transaction_read_only = on;
ALTER ROLE dg_sched SET statement_timeout = '10s';
ALTER ROLE dg_compact SET statement_timeout = '120s';

-- dg_backup (M0.6, docs/specs/M0.6.md §4.5): pg_dump of the whole database. pg_dump turns
-- row_security off and fails if a policy would hide rows, so this is the single role that
-- bypasses RLS. It reads everything (pg_read_all_data) and writes nothing except ops_run
-- (grants in migration 0005_ops). Sessions start read-only; the ops code opts into a read-write
-- transaction only to record a run. A test keeps it the only BYPASSRLS role.
ALTER ROLE dg_backup BYPASSRLS;
GRANT pg_read_all_data TO dg_backup;
ALTER ROLE dg_backup SET default_transaction_read_only = on;
ALTER ROLE dg_backup SET statement_timeout = 0;
