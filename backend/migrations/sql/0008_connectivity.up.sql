-- 0008_connectivity (docs/specs/M1.1.md §5): the connectivity framework.
--
-- Data keys and encrypted credentials, connection health columns, sync run detail, account
-- links across routes, duplicate review, data quality findings, link suggestions, institution
-- notices, /v1/sync for the new entities and its compaction horizon, and the three narrow roles
-- dg_cred (credentials only), dg_sched (due connections only) and dg_compact (sync log cleanup).

-- ───────────── data keys (§3.2). One row per household, purpose and version; the key is stored
-- only wrapped by the vault's kek_v<N>. Deleting a household's rows crypto-shreds its data.
CREATE TABLE data_key (
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  purpose TEXT NOT NULL CHECK (purpose IN ('payload', 'credential')),
  version INT NOT NULL CHECK (version >= 1),
  kek_version INT NOT NULL CHECK (kek_version >= 1),
  wrapped BYTEA NOT NULL CHECK (length(wrapped) BETWEEN 40 AND 128),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  retired_at TIMESTAMPTZ,
  PRIMARY KEY (household_id, purpose, version)
);

-- ───────────── connection credentials (§3.3): provider tokens created at runtime (Plaid Link,
-- M1.3), sealed with the household's `credential` data key. Only dg_cred can touch this table.
CREATE TABLE connection_credential (
  connection_id UUID PRIMARY KEY,
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  key_version INT NOT NULL CHECK (key_version >= 1),
  secret_enc BYTEA NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  rotated_at TIMESTAMPTZ,
  FOREIGN KEY (connection_id, household_id) REFERENCES connection(id, household_id) ON DELETE CASCADE
);

-- ───────────── connection health and scheduling (§3.7, §3.11)
ALTER TABLE connection
  ADD COLUMN display_name TEXT,
  ADD COLUMN status_since TIMESTAMPTZ,
  ADD COLUMN first_failure_at TIMESTAMPTZ,
  ADD COLUMN failure_count INT NOT NULL DEFAULT 0 CHECK (failure_count >= 0),
  ADD COLUMN next_sync_at TIMESTAMPTZ,
  ADD CONSTRAINT connection_adapter_known CHECK (adapter IN (
    'plaid', 'flinks', 'snaptrade', 'questrade', 'wealthsimple', 'financekit', 'file', 'email',
    'wallet', 'fixture')),
  ADD CONSTRAINT connection_error_code_known CHECK (last_error_code IS NULL OR last_error_code ~ '^[A-Za-z_]+$');
UPDATE connection SET status_since = COALESCE(last_success_at, created_at);
ALTER TABLE connection ALTER COLUMN status_since SET DEFAULT now(), ALTER COLUMN status_since SET NOT NULL;
CREATE INDEX connection_due ON connection (next_sync_at) WHERE status <> 'disabled';

ALTER TABLE sync_run
  ADD COLUMN trigger TEXT NOT NULL DEFAULT 'scheduled'
    CHECK (trigger IN ('scheduled', 'manual', 'app_open', 'repair', 'webhook')),
  ADD COLUMN error_code TEXT CHECK (error_code IS NULL OR error_code IN (
    'auth_required', 'mfa_required', 'institution_down', 'rate_limited', 'provider_error',
    'bad_data', 'consent_revoked', 'internal')),
  ADD COLUMN adapter_version TEXT,
  ADD CONSTRAINT sync_run_outcome_known CHECK (outcome IS NULL OR outcome IN ('success', 'partial', 'failed', 'skipped')),
  ADD CONSTRAINT sync_run_counts_object CHECK (counts IS NULL OR jsonb_typeof(counts) = 'object');
CREATE INDEX sync_run_connection_started ON sync_run (connection_id, started_at DESC);

-- ───────────── account links across routes (§3.6)
ALTER TABLE provider_account_link
  ADD COLUMN name TEXT,
  ADD COLUMN history_from DATE,
  ADD COLUMN invert_amounts BOOLEAN NOT NULL DEFAULT false,
  ADD COLUMN unlinked_at TIMESTAMPTZ;
CREATE INDEX provider_account_link_account ON provider_account_link (account_id);

-- ───────────── raw records (§3.2): payload_enc is sealed with data key `key_version`.
ALTER TABLE raw_record
  ADD COLUMN key_version INT NOT NULL DEFAULT 1 CHECK (key_version >= 1),
  ADD CONSTRAINT raw_record_kind_known CHECK (kind IN (
    'txn', 'balance', 'holding', 'activity', 'statement_line', 'email_alert', 'wallet_tap'));
ALTER TABLE raw_record ALTER COLUMN key_version DROP DEFAULT;
CREATE INDEX raw_record_connection_received ON raw_record (connection_id, received_at, id);

-- ───────────── ledger projection (§3.5)
ALTER TABLE txn ADD COLUMN connection_id UUID,
  ADD CONSTRAINT txn_connection_fkey FOREIGN KEY (connection_id, household_id)
    REFERENCES connection(id, household_id) ON DELETE SET NULL (connection_id);
CREATE INDEX txn_account_posted ON txn (account_id, posted_on DESC NULLS FIRST);
CREATE INDEX txn_household_dedupe ON txn (household_id, dedupe_key);
-- A surrogate key so /v1/sync can name a balance with one uuid (the PK has a timestamptz, whose
-- text form depends on the session's time zone).
ALTER TABLE balance_observation ADD COLUMN id UUID NOT NULL DEFAULT gen_random_uuid(),
  ADD CONSTRAINT balance_observation_id_key UNIQUE (id);

-- FR-007: possible duplicates are held for review, never deleted.
CREATE TABLE txn_duplicate_review (
  id UUID PRIMARY KEY,
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  txn_id UUID NOT NULL,
  duplicate_of_txn_id UUID NOT NULL,
  score NUMERIC(4,3) NOT NULL CHECK (score BETWEEN 0 AND 1),
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'confirmed', 'dismissed')),
  engine_version TEXT NOT NULL,
  decided_by TEXT,
  decided_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (txn_id, duplicate_of_txn_id),
  CHECK (txn_id <> duplicate_of_txn_id),
  CHECK ((status = 'pending') = (decided_at IS NULL)),
  FOREIGN KEY (txn_id, household_id) REFERENCES txn(id, household_id) ON DELETE CASCADE,
  FOREIGN KEY (duplicate_of_txn_id, household_id) REFERENCES txn(id, household_id) ON DELETE CASCADE
);
CREATE INDEX txn_duplicate_review_pending ON txn_duplicate_review (household_id) WHERE status = 'pending';

-- The transactions totals may count: not superseded (posted, or confirmed as a duplicate) and not
-- held as a possible duplicate. RLS applies through security_invoker. Later milestones (budgets,
-- spending, net worth) read this, never `txn` directly.
CREATE VIEW txn_current WITH (security_invoker = true) AS
  SELECT t.* FROM txn t
  WHERE t.superseded_by IS NULL
    AND NOT EXISTS (SELECT 1 FROM txn_duplicate_review d
                    WHERE d.txn_id = t.id AND d.status IN ('pending', 'confirmed'));

-- FR-325: one open finding per account and check.
CREATE TABLE data_quality_finding (
  id UUID PRIMARY KEY,
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  account_id UUID NOT NULL,
  check_kind TEXT NOT NULL CHECK (check_kind IN ('inverted_sign', 'currency_mismatch', 'stale_liability', 'missing_balance')),
  detail JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(detail) = 'object'),
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'fixed', 'dismissed')),
  engine_version TEXT NOT NULL,
  inputs_hash TEXT NOT NULL,
  first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  resolved_at TIMESTAMPTZ,
  CHECK ((status = 'open') = (resolved_at IS NULL)),
  FOREIGN KEY (account_id, household_id) REFERENCES account(id, household_id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX data_quality_finding_open ON data_quality_finding (account_id, check_kind) WHERE status = 'open';

-- FR-323: "is this the same account as ...?"
CREATE TABLE link_suggestion (
  id UUID PRIMARY KEY,
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  connection_id UUID NOT NULL,
  external_account_id TEXT NOT NULL,
  new_account_id UUID NOT NULL,       -- the account created for the provider account
  candidate_account_id UUID NOT NULL, -- the existing account it may be
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'dismissed')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  decided_at TIMESTAMPTZ,
  UNIQUE (connection_id, external_account_id, candidate_account_id),
  CHECK (new_account_id <> candidate_account_id),
  CHECK ((status = 'pending') = (decided_at IS NULL)),
  FOREIGN KEY (connection_id, household_id) REFERENCES connection(id, household_id) ON DELETE CASCADE,
  FOREIGN KEY (new_account_id, household_id) REFERENCES account(id, household_id) ON DELETE CASCADE,
  FOREIGN KEY (candidate_account_id, household_id) REFERENCES account(id, household_id) ON DELETE CASCADE
);

DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['data_key', 'connection_credential', 'txn_duplicate_review',
                           'data_quality_finding', 'link_suggestion'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format($p$CREATE POLICY hh_isolation ON %I
                     USING (household_id = app_household())
                     WITH CHECK (household_id = app_household())$p$, t);
  END LOOP;
END $$;

-- ───────────── FR-324: institution notices (system data, like `institution`). Operators write
-- them through two audited definer functions that only dg_jobctl may call (as with M0.8's jobs).
CREATE TABLE institution_notice (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  institution_id UUID NOT NULL REFERENCES institution(id),
  severity severity NOT NULL DEFAULT 'warning',
  title TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
  body TEXT NOT NULL CHECK (length(body) <= 2000),
  starts_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  ends_at TIMESTAMPTZ,
  created_by TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (ends_at IS NULL OR ends_at >= starts_at)
);
CREATE INDEX institution_notice_active ON institution_notice (institution_id) WHERE ends_at IS NULL;

CREATE FUNCTION ops_post_notice(p_institution uuid, p_severity severity, p_title text,
                                p_body text, p_actor text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE v_id uuid;
BEGIN
  IF p_actor IS NULL OR p_actor !~ '^user:[0-9a-f-]{36}$' THEN
    RAISE EXCEPTION 'actor must be user:<uuid>' USING ERRCODE = 'invalid_parameter_value';
  END IF;
  INSERT INTO institution_notice (institution_id, severity, title, body, created_by)
  VALUES (p_institution, p_severity, p_title, p_body, p_actor) RETURNING id INTO v_id;
  INSERT INTO audit_log (household_id, actor, action, target_kind, target_id, meta)
  VALUES (NULL, p_actor, 'ops.notice_posted', 'institution_notice', v_id::text,
          jsonb_build_object('institution_id', p_institution, 'severity', p_severity::text));
  RETURN v_id;
END $$;

CREATE FUNCTION ops_end_notice(p_notice uuid, p_actor text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  IF p_actor IS NULL OR p_actor !~ '^user:[0-9a-f-]{36}$' THEN
    RAISE EXCEPTION 'actor must be user:<uuid>' USING ERRCODE = 'invalid_parameter_value';
  END IF;
  UPDATE institution_notice SET ends_at = now() WHERE id = p_notice AND ends_at IS NULL;
  IF NOT FOUND THEN RETURN false; END IF;
  INSERT INTO audit_log (household_id, actor, action, target_kind, target_id)
  VALUES (NULL, p_actor, 'ops.notice_ended', 'institution_notice', p_notice::text);
  RETURN true;
END $$;
REVOKE ALL ON FUNCTION ops_post_notice(uuid, severity, text, text, text), ops_end_notice(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops_post_notice(uuid, severity, text, text, text), ops_end_notice(uuid, text) TO dg_jobctl;

-- ───────────── money as JSON for /v1/sync rows: {"amount": "123.45", "currency": "CAD"}
-- (docs/02 §5), never a JSON number.
CREATE FUNCTION money_doc(amount_minor bigint, code char(3)) RETURNS jsonb
LANGUAGE sql STABLE PARALLEL SAFE SET search_path = public, pg_temp AS $$
  SELECT CASE WHEN amount_minor IS NULL THEN NULL ELSE jsonb_build_object(
    'amount', round(amount_minor::numeric / (10::numeric ^ c.minor_units), c.minor_units)::text,
    'currency', c.code) END
  FROM currency c WHERE c.code = money_doc.code
$$;

-- ───────────── grants for the app role
GRANT SELECT, INSERT ON data_key TO dg_app;
GRANT SELECT, INSERT, UPDATE ON txn_duplicate_review, data_quality_finding, link_suggestion TO dg_app;
GRANT SELECT ON txn_current, institution_notice TO dg_app;
GRANT EXECUTE ON FUNCTION money_doc(bigint, char) TO dg_app;

-- dg_cred (§3.3): the only role that can read or write connection credentials, under household RLS.
GRANT USAGE ON SCHEMA public TO dg_cred;
GRANT SELECT, INSERT, UPDATE, DELETE ON connection_credential TO dg_cred;
GRANT SELECT, INSERT ON data_key TO dg_cred;
GRANT EXECUTE ON FUNCTION app_household() TO dg_cred;

-- dg_sched (§3.11): which connections are due, across households, and nothing else.
GRANT USAGE ON SCHEMA public TO dg_sched;
GRANT SELECT (id, household_id, next_sync_at, status) ON connection TO dg_sched;
CREATE POLICY sched_due ON connection FOR SELECT TO dg_sched USING (true);

-- ───────────── /v1/sync: compaction horizon (§3.12). Cursors below it get 410.
ALTER TABLE sync_epoch ADD COLUMN compacted_below XID8 NOT NULL DEFAULT '0';
-- dg_compact deletes old log rows across households and moves the horizon; nothing else.
GRANT USAGE ON SCHEMA public TO dg_compact;
GRANT SELECT, DELETE ON sync_change TO dg_compact;
GRANT SELECT, UPDATE (compacted_below) ON sync_epoch TO dg_compact;
CREATE POLICY sync_change_compact ON sync_change FOR SELECT TO dg_compact USING (true);
CREATE POLICY sync_change_compact_delete ON sync_change FOR DELETE TO dg_compact USING (true);

-- dg_ops (console operator pages, M0.8): the notices list, institution names for its form, and
-- the compaction horizon for the sync panel. System data only, as M0.8 decided for operators.
GRANT SELECT ON institution_notice TO dg_ops;
GRANT SELECT (id, name) ON institution TO dg_ops;
GRANT SELECT (compacted_below) ON sync_epoch TO dg_ops;

-- The new synced tables (keep in step with dollarguru.contexts.platform.domain.sync.ENTITIES).
CREATE TRIGGER sync_log AFTER INSERT OR UPDATE OR DELETE ON institution_notice
  FOR EACH ROW EXECUTE FUNCTION sync_log('institution_notice', '', 'id');
CREATE TRIGGER sync_log AFTER INSERT OR UPDATE OR DELETE ON connection
  FOR EACH ROW EXECUTE FUNCTION sync_log('connection', 'household_id', 'id');
CREATE TRIGGER sync_log AFTER INSERT OR UPDATE OR DELETE ON provider_account_link
  FOR EACH ROW EXECUTE FUNCTION sync_log('provider_account_link', 'household_id', 'connection_id', 'external_account_id');
CREATE TRIGGER sync_log AFTER INSERT OR UPDATE OR DELETE ON sync_run
  FOR EACH ROW EXECUTE FUNCTION sync_log('sync_run', 'household_id', 'id');
CREATE TRIGGER sync_log AFTER INSERT OR UPDATE OR DELETE ON txn
  FOR EACH ROW EXECUTE FUNCTION sync_log('txn', 'household_id', 'id');
CREATE TRIGGER sync_log AFTER INSERT OR UPDATE OR DELETE ON balance_observation
  FOR EACH ROW EXECUTE FUNCTION sync_log('balance_observation', 'household_id', 'id');
CREATE TRIGGER sync_log AFTER INSERT OR UPDATE OR DELETE ON txn_duplicate_review
  FOR EACH ROW EXECUTE FUNCTION sync_log('txn_duplicate_review', 'household_id', 'id');
CREATE TRIGGER sync_log AFTER INSERT OR UPDATE OR DELETE ON data_quality_finding
  FOR EACH ROW EXECUTE FUNCTION sync_log('data_quality_finding', 'household_id', 'id');
CREATE TRIGGER sync_log AFTER INSERT OR UPDATE OR DELETE ON link_suggestion
  FOR EACH ROW EXECUTE FUNCTION sync_log('link_suggestion', 'household_id', 'id');
