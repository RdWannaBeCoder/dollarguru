-- M0.8 web console shell (after M0.6 0005_ops) (docs/specs/M0.8.md §3.2, §3.3, §5). Runs as dg_owner.
-- The dg_ops role must exist first (infra/postgres/roles.sql).

-- ───────────── operator (staff) grants. User-scoped (CLAUDE.md #6): keyed by user_id, RLS on
-- app.user_id. Only the owner role writes them (the CLI), so no web route can make an operator.
CREATE TABLE operator_grant (
  user_id UUID PRIMARY KEY REFERENCES app_user ON DELETE CASCADE,
  granted_at TIMESTAMPTZ NOT NULL,
  granted_by TEXT NOT NULL CHECK (length(granted_by) BETWEEN 1 AND 200),
  note TEXT CHECK (note IS NULL OR length(note) <= 500),
  revoked_at TIMESTAMPTZ,
  CHECK (revoked_at IS NULL OR revoked_at >= granted_at));
ALTER TABLE operator_grant ENABLE ROW LEVEL SECURITY;
ALTER TABLE operator_grant FORCE ROW LEVEL SECURITY;
CREATE POLICY user_isolation ON operator_grant FOR SELECT TO dg_app USING (user_id = app_user_id());
CREATE POLICY operator_admin ON operator_grant TO dg_owner USING (true) WITH CHECK (true);
GRANT SELECT ON operator_grant TO dg_app;

-- ───────────── passkey step-up. Ops pages need a passkey assertion in the last 15 minutes;
-- step_up_at alone also moves on a web Sign in with Apple, which is not enough for them.
ALTER TABLE auth_session ADD COLUMN passkey_at TIMESTAMPTZ;
ALTER TABLE auth_session ADD CONSTRAINT auth_session_passkey_console
  CHECK (passkey_at IS NULL OR kind = 'console');
GRANT UPDATE (step_up_at, passkey_at) ON auth_session TO dg_app;

-- ───────────── dg_ops: read-only operator view of system health (§3.3). No household data:
-- column grants leave out job args, event payloads and household ids, and a RESTRICTIVE policy
-- keeps it on the system audit chain even if it set app.household_id itself.
GRANT USAGE ON SCHEMA public TO dg_ops;
GRANT SELECT ON alembic_version TO dg_ops;

GRANT SELECT ON audit_log TO dg_ops;
CREATE POLICY ops_read ON audit_log FOR SELECT TO dg_ops USING (household_id IS NULL);
CREATE POLICY ops_system_only ON audit_log AS RESTRICTIVE FOR SELECT TO dg_ops
  USING (household_id IS NULL);

GRANT SELECT (id, type, created_at, processed_at) ON outbox_event TO dg_ops;
CREATE POLICY ops_read ON outbox_event FOR SELECT TO dg_ops USING (true);

GRANT SELECT (id, queue_name, task_name, status, attempts, scheduled_at, priority, worker_id)
  ON procrastinate_jobs TO dg_ops;
GRANT SELECT ON procrastinate_events, procrastinate_workers, procrastinate_periodic_defers
  TO dg_ops;

GRANT SELECT (base, quote, as_of, source, fetched_at) ON fx_rate TO dg_ops;

-- M0.6's ops_run (backups, copies, drills, deploys, catch-ups): run records, not household data.
-- `detail` is left out; the health page needs only kind, status and times.
GRANT SELECT (id, kind, status, started_at, finished_at, host) ON ops_run TO dg_ops;
CREATE POLICY ops_run_console_read ON ops_run FOR SELECT TO dg_ops USING (true);

-- ───────────── jobs Retry / Cancel (Rahul's Q4 choice). dg_jobctl has no table rights; it can only
-- run these two functions, which check the job's state, use Procrastinate's own functions and
-- audit the action on the system chain in the same transaction.
CREATE FUNCTION ops_retry_job(p_job_id bigint, p_actor text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE v_task text;
BEGIN
  IF p_actor IS NULL OR p_actor !~ '^user:[0-9a-f-]{36}$' THEN
    RAISE EXCEPTION 'actor must be user:<uuid>' USING ERRCODE = 'invalid_parameter_value';
  END IF;
  SELECT task_name INTO v_task FROM procrastinate_jobs
   WHERE id = p_job_id AND status = 'failed' FOR UPDATE;
  IF v_task IS NULL THEN RETURN false; END IF;
  PERFORM procrastinate_retry_job_v2(p_job_id, now(), NULL, NULL, NULL);
  INSERT INTO audit_log (household_id, actor, action, target_kind, target_id, meta)
  VALUES (NULL, p_actor, 'ops.job_retried', 'job', p_job_id::text, jsonb_build_object('task', v_task));
  RETURN true;
END $$;

CREATE FUNCTION ops_cancel_job(p_job_id bigint, p_actor text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE v_task text; v_status procrastinate_job_status;
BEGIN
  IF p_actor IS NULL OR p_actor !~ '^user:[0-9a-f-]{36}$' THEN
    RAISE EXCEPTION 'actor must be user:<uuid>' USING ERRCODE = 'invalid_parameter_value';
  END IF;
  SELECT task_name, status INTO v_task, v_status FROM procrastinate_jobs
   WHERE id = p_job_id AND status IN ('todo', 'doing') FOR UPDATE;
  IF v_task IS NULL THEN RETURN false; END IF;
  -- todo: cancelled at once; doing: the worker is asked to abort (Procrastinate semantics).
  PERFORM procrastinate_cancel_job_v1(p_job_id, v_status = 'doing', false);
  INSERT INTO audit_log (household_id, actor, action, target_kind, target_id, meta)
  VALUES (NULL, p_actor, 'ops.job_cancelled', 'job', p_job_id::text,
          jsonb_build_object('task', v_task, 'was', v_status::text));
  RETURN true;
END $$;

REVOKE ALL ON FUNCTION ops_retry_job(bigint, text), ops_cancel_job(bigint, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops_retry_job(bigint, text), ops_cancel_job(bigint, text) TO dg_jobctl;
