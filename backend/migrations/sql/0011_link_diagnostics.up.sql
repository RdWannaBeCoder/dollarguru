-- 0011_link_diagnostics (docs/specs/M1.3.md §15): why a Plaid Link attempt ended the way it did.
--
-- Link runs on the phone between Plaid and the bank, so the server sees nothing of a failed
-- sign-in unless the app reports it. These columns keep Plaid's own ids (what Plaid support asks
-- for) and the steps Link went through. Codes and ids only: never a credential, an account, a
-- search term or Plaid's message text. Deleted with the session after 7 days.
ALTER TABLE link_session
  ADD COLUMN provider_session_id TEXT
    CHECK (provider_session_id IS NULL OR provider_session_id ~ '^[A-Za-z0-9_-]{1,64}$'),
  ADD COLUMN provider_request_id TEXT
    CHECK (provider_request_id IS NULL OR provider_request_id ~ '^[A-Za-z0-9_-]{1,64}$'),
  ADD COLUMN exit_status TEXT CHECK (exit_status IS NULL OR exit_status ~ '^[a-z0-9_]{1,64}$'),
  ADD COLUMN events JSONB NOT NULL DEFAULT '[]'
    CHECK (jsonb_typeof(events) = 'array' AND jsonb_array_length(events) <= 500);
-- dg_ops (console Ops > Sync): the attempt's steps and Plaid's ids, still no household, bank,
-- account or token.
GRANT SELECT (completed_at, provider_session_id, provider_request_id, exit_status, events)
  ON link_session TO dg_ops;
