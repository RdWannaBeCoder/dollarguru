-- 0004_procrastinate (docs/specs/M0.5.md §3, §4.1, §4.2): grants for the job queue. The schema
-- itself is vendored/procrastinate-3.12.0-schema.sql, applied just before this file.
--
-- dg_queue: the worker's queue connection (fetch, lock, finish, retry, periodic defers, LISTEN).
-- dg_app:   defer only, so a job is enqueued in the same transaction as the data change (ADR-003).
--           It can insert a job and learn its id, never read or change other jobs.
-- procrastinate_jobs has no household_id and no RLS: job args carry ids only (spec §4.1).

-- Postgres lets PUBLIC execute every new function; nobody but these two roles needs them.
DO $$ DECLARE f regprocedure; BEGIN
  FOR f IN SELECT p.oid::regprocedure FROM pg_proc p
           WHERE p.pronamespace = 'public'::regnamespace AND p.proname LIKE 'procrastinate\_%' LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO dg_queue', f);
  END LOOP;
END $$;

GRANT USAGE ON SCHEMA public TO dg_queue;
GRANT SELECT, INSERT, UPDATE, DELETE
  ON procrastinate_jobs, procrastinate_events, procrastinate_periodic_defers, procrastinate_workers
  TO dg_queue;
GRANT USAGE, SELECT ON SEQUENCE procrastinate_jobs_id_seq, procrastinate_events_id_seq,
  procrastinate_periodic_defers_id_seq, procrastinate_workers_id_seq TO dg_queue;

GRANT EXECUTE ON FUNCTION procrastinate_defer_jobs_v2(procrastinate_job_to_defer_v2[]) TO dg_app;
GRANT INSERT ON procrastinate_jobs TO dg_app;
GRANT SELECT (id) ON procrastinate_jobs TO dg_app;   -- INSERT … RETURNING id
GRANT INSERT ON procrastinate_events TO dg_app;      -- the 'deferred' event written by a trigger
GRANT USAGE ON SEQUENCE procrastinate_jobs_id_seq, procrastinate_events_id_seq TO dg_app;
