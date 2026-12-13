-- Reverses 0004_procrastinate: drops Procrastinate's tables, functions and types (and any jobs).
DROP TABLE IF EXISTS procrastinate_events, procrastinate_periodic_defers, procrastinate_jobs,
  procrastinate_workers CASCADE;
DO $$ DECLARE f regprocedure; BEGIN
  FOR f IN SELECT p.oid::regprocedure FROM pg_proc p
           WHERE p.pronamespace = 'public'::regnamespace AND p.proname LIKE 'procrastinate\_%' LOOP
    EXECUTE format('DROP FUNCTION %s', f);
  END LOOP;
END $$;
DROP TYPE IF EXISTS procrastinate_job_to_defer_v2, procrastinate_lock_mode,
  procrastinate_job_event_type, procrastinate_job_status;
