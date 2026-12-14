-- 0005_ops (docs/specs/M0.6.md §4.5): one row per backup, offsite copy, restore drill, deploy and
-- scheduler catch-up, so the host's health is visible (console in M0.8, push in M1.13).
--
-- Global ops metadata: no household data, so no household_id (catalogue allowlist). RLS is still
-- on so each writer is held to what it may write:
--   dg_backup  (the ops container: backup, drill, deploy) inserts and finishes any run. It also
--              bypasses RLS for pg_dump (roles.sql), so its grants are its real limit.
--   dg_app     (the worker) reads every run and records its own catch-up runs only.
-- `detail` is a small JSON object; the app refuses secret-looking keys before writing it.
CREATE TABLE ops_run (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  kind        text NOT NULL CHECK (kind IN ('backup', 'backup_copy', 'drill', 'deploy', 'catch_up')),
  status      text NOT NULL CHECK (status IN ('running', 'ok', 'failed')),
  started_at  timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  host        text NOT NULL CHECK (length(host) BETWEEN 1 AND 128),
  detail      jsonb NOT NULL DEFAULT '{}'::jsonb
              CHECK (jsonb_typeof(detail) = 'object' AND octet_length(detail::text) <= 16384),
  CHECK ((status = 'running') = (finished_at IS NULL)),
  CHECK (finished_at IS NULL OR finished_at >= started_at)
);
CREATE INDEX ops_run_kind_started ON ops_run (kind, started_at DESC);

ALTER TABLE ops_run ENABLE ROW LEVEL SECURITY;
ALTER TABLE ops_run FORCE ROW LEVEL SECURITY;
CREATE POLICY ops_run_read ON ops_run FOR SELECT TO dg_app, dg_backup USING (true);
CREATE POLICY ops_run_ops_insert ON ops_run FOR INSERT TO dg_backup WITH CHECK (true);
CREATE POLICY ops_run_ops_finish ON ops_run FOR UPDATE TO dg_backup USING (true) WITH CHECK (true);
CREATE POLICY ops_run_catch_up ON ops_run FOR INSERT TO dg_app
  WITH CHECK (kind = 'catch_up' AND status <> 'running');

GRANT SELECT, INSERT ON ops_run TO dg_app, dg_backup;
GRANT UPDATE (status, finished_at, detail) ON ops_run TO dg_backup;
