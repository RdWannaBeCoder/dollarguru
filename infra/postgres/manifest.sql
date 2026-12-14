-- Backup manifest (docs/specs/M0.6.md §4.7): what the database holds, read in the same snapshot
-- as the pg_dump it describes. Run as dg_backup with row_security off. One JSON object out;
-- the same definitions as contexts/platform/infrastructure/ops_store.py (a test compares them).
SELECT json_build_object(
  'format', 1,
  'created_at', to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"'),
  'alembic_revision', (SELECT version_num FROM alembic_version),
  'server_version', current_setting('server_version'),
  'table_counts', (
    SELECT coalesce(json_object_agg(c.relname, (xpath('/row/n/text()',
             query_to_xml(format('SELECT count(*) AS n FROM %I', c.relname), false, true, '')))[1]::text::bigint
           ORDER BY c.relname), '{}'::json)
    FROM pg_class c
    WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')),
  'audit_heads', (
    SELECT coalesce(json_object_agg(coalesce(h.household_id::text, 'system'), h.row_hash), '{}'::json)
    FROM (SELECT DISTINCT ON (household_id) household_id, row_hash
          FROM audit_log ORDER BY household_id, id DESC) h)
);
