-- 0011_link_diagnostics down: back to 0010_plaid.
REVOKE SELECT (completed_at) ON link_session FROM dg_ops;
ALTER TABLE link_session
  DROP COLUMN events,
  DROP COLUMN exit_status,
  DROP COLUMN provider_request_id,
  DROP COLUMN provider_session_id;
