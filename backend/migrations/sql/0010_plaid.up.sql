-- 0010_plaid (docs/specs/M1.3.md §5): connecting banks through Plaid Link.
--
-- A Link handshake (`link_session`), the deployment-wide Plaid Item count (`provider_quota`),
-- Plaid's Item reference and products on `connection`, primary/secondary routes for joint
-- accounts, Plaid's withdrawn transactions (`provider_removed` voids), `liability` raw records
-- and the `link` / `followup` sync triggers. No new database role.

-- ───────────── one Link handshake (§3.3). The API writes the request and the sealed public
-- token; the worker writes the link token and the outcome. Never synced to the phone.
CREATE TABLE link_session (
  id UUID PRIMARY KEY,
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  user_id UUID NOT NULL,  -- who opened it: only they may read its link token
  person_id UUID,
  adapter TEXT NOT NULL CHECK (adapter IN ('plaid')),
  mode TEXT NOT NULL CHECK (mode IN ('create', 'update')),
  connection_id UUID,  -- update mode: the connection; create mode: the new one once done
  status TEXT NOT NULL CHECK (status IN (
    'pending', 'ready', 'exchanging', 'done', 'duplicate', 'failed', 'expired', 'exited')),
  -- Plaid's link_token is handed to the app to open Link; it can't read data on its own.
  link_token TEXT,
  -- Link's public token, sealed to the worker's intake key (the API holds no key to open it).
  public_token_sealed BYTEA,
  institution_ext_id TEXT CHECK (institution_ext_id IS NULL OR institution_ext_id ~ '^[A-Za-z0-9_]{1,64}$'),
  institution_name TEXT CHECK (institution_name IS NULL OR length(institution_name) <= 200),
  -- Link's account list: ids, names, last 4 digits, type and subtype. Never a full number.
  accounts JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(accounts) = 'array'),
  error_code TEXT CHECK (error_code IS NULL OR error_code ~ '^[A-Za-z0-9_]{1,64}$'),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  expires_at TIMESTAMPTZ NOT NULL,
  completed_at TIMESTAMPTZ,
  UNIQUE (id, household_id),
  CHECK ((mode = 'update') <= (connection_id IS NOT NULL)),
  CHECK (status NOT IN ('done', 'duplicate') OR connection_id IS NOT NULL),
  FOREIGN KEY (person_id, household_id) REFERENCES person(id, household_id),
  FOREIGN KEY (connection_id, household_id) REFERENCES connection(id, household_id) ON DELETE CASCADE
);
CREATE INDEX link_session_expiry ON link_session (household_id, expires_at);
ALTER TABLE link_session ENABLE ROW LEVEL SECURITY;
ALTER TABLE link_session FORCE ROW LEVEL SECURITY;
CREATE POLICY hh_isolation ON link_session
  USING (household_id = app_household()) WITH CHECK (household_id = app_household());
GRANT SELECT, INSERT, UPDATE, DELETE ON link_session TO dg_app;
-- dg_ops (console Ops > Sync): outcome counts only, never tokens, institutions or accounts.
GRANT SELECT (adapter, mode, status, error_code, created_at) ON link_session TO dg_ops;
CREATE POLICY ops_read ON link_session FOR SELECT TO dg_ops USING (true);

-- ───────────── the Plaid Item count (§3.5). Plaid's free Trial allows 10 Production Items per
-- Plaid team, ever (removing an Item doesn't give its slot back), so the count is per deployment,
-- not per household. System table: no household data. Warn only; Plaid refuses at its cap.
CREATE TABLE provider_quota (
  provider TEXT NOT NULL CHECK (provider IN ('plaid')),
  environment TEXT NOT NULL CHECK (environment IN ('sandbox', 'production')),
  item_cap INT NOT NULL CHECK (item_cap >= 0),
  items_created INT NOT NULL DEFAULT 0 CHECK (items_created >= 0),
  -- Set by a worker that holds this environment's keys when it starts, cleared by one that
  -- doesn't: the API (which never sees the keys) tells the app whether linking can work.
  worker_ready_at TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (provider, environment)
);
INSERT INTO provider_quota (provider, environment, item_cap) VALUES
  ('plaid', 'production', 10),
  ('plaid', 'sandbox', 0);  -- 0: no cap (Sandbox Items are free and unlimited)
GRANT SELECT ON provider_quota TO dg_app, dg_ops;
GRANT UPDATE (items_created, worker_ready_at, updated_at) ON provider_quota TO dg_app;

-- ───────────── connections: Plaid's Item, kept as a keyed hash (webhook routing later), and
-- what the Item has: products granted and skipped, the Plaid institution id (duplicate guard).
ALTER TABLE connection
  ADD COLUMN provider_item_ref TEXT CHECK (provider_item_ref IS NULL OR provider_item_ref ~ '^[0-9a-f]{64}$'),
  ADD COLUMN provider_meta JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(provider_meta) = 'object');
-- One live Plaid Item per person and Plaid institution (the duplicate guard's backstop).
CREATE UNIQUE INDEX connection_plaid_item ON connection
  (household_id, person_id, (provider_meta ->> 'institution_ext_id')) NULLS NOT DISTINCT
  WHERE adapter = 'plaid' AND status <> 'disabled' AND provider_meta ? 'institution_ext_id';

-- ───────────── joint accounts seen through two logins (§3.6): the second route is stored but
-- not projected until the first stops working.
ALTER TABLE provider_account_link ADD COLUMN role TEXT NOT NULL DEFAULT 'primary'
  CHECK (role IN ('primary', 'secondary'));

-- ───────────── Plaid's raw kinds, triggers and withdrawn transactions
ALTER TABLE raw_record DROP CONSTRAINT raw_record_kind_known,
  ADD CONSTRAINT raw_record_kind_known CHECK (kind IN (
    'txn', 'balance', 'holding', 'activity', 'liability', 'statement_line', 'email_alert',
    'wallet_tap'));
ALTER TABLE sync_run DROP CONSTRAINT sync_run_trigger_check,
  ADD CONSTRAINT sync_run_trigger_check CHECK (trigger IN (
    'scheduled', 'manual', 'app_open', 'repair', 'webhook', 'import', 'link', 'followup'));
ALTER TABLE txn DROP CONSTRAINT txn_void_reason_check,
  ADD CONSTRAINT txn_void_reason_check CHECK (
    void_reason IS NULL OR void_reason IN ('import_undone', 'manual_void', 'provider_removed'));

-- ───────────── the daily file purge (§3.10, carried over from M1.2) records its counts.
ALTER TABLE ops_run DROP CONSTRAINT ops_run_kind_check,
  ADD CONSTRAINT ops_run_kind_check
    CHECK (kind IN ('backup', 'backup_copy', 'drill', 'deploy', 'catch_up', 'purge'));
CREATE POLICY ops_run_purge ON ops_run FOR INSERT TO dg_app
  WITH CHECK (kind = 'purge' AND status <> 'running');
