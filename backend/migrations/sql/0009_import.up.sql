-- 0009_import (docs/specs/M1.2.md §5): statement files and manual entry.
--
-- Uploaded statements (`document`) and what was read from them (`extraction`), the preview and
-- commit of an import (`import_batch`), saved CSV column mappings (`import_profile`), the
-- record of every Claude call (`llm_usage`), keyed account-number hashes on links, voided
-- transactions, and manual balance corrections. No new database role.

-- ───────────── documents (docs/01 context G; statements only until Phase 4)
CREATE TABLE document (
  id UUID PRIMARY KEY,
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  person_id UUID,
  kind TEXT NOT NULL DEFAULT 'statement' CHECK (kind IN ('statement')),
  format TEXT NOT NULL CHECK (format IN ('pdf', 'ofx', 'qif', 'csv')),
  blob_id TEXT CHECK (blob_id ~ '^[0-9a-f]{64}$'),  -- NULL once the person deletes the file
  key_version INT NOT NULL CHECK (key_version >= 1),
  content_hmac TEXT NOT NULL CHECK (content_hmac ~ '^[0-9a-f]{64}$'),
  bytes INT NOT NULL CHECK (bytes BETWEEN 1 AND 20971520),
  pages INT CHECK (pages IS NULL OR pages BETWEEN 1 AND 60),
  captured_via TEXT NOT NULL CHECK (captured_via IN ('upload', 'share_sheet', 'console')),
  uploaded_by TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at TIMESTAMPTZ,
  retention_until DATE,
  UNIQUE (id, household_id),
  CHECK ((deleted_at IS NULL) = (blob_id IS NOT NULL)),
  FOREIGN KEY (person_id, household_id) REFERENCES person(id, household_id)
);
CREATE UNIQUE INDEX document_content ON document (household_id, content_hmac) WHERE deleted_at IS NULL;

CREATE TABLE llm_usage (
  id UUID PRIMARY KEY,
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  purpose TEXT NOT NULL CHECK (purpose IN ('statement_extraction')),
  model TEXT NOT NULL,
  input_tokens INT NOT NULL CHECK (input_tokens >= 0),
  output_tokens INT NOT NULL CHECK (output_tokens >= 0),
  cost_micros BIGINT NOT NULL CHECK (cost_micros >= 0),  -- US$ millionths, from the price table
  document_id UUID,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (id, household_id),
  FOREIGN KEY (document_id, household_id) REFERENCES document(id, household_id) ON DELETE SET NULL (document_id)
);
CREATE INDEX llm_usage_month ON llm_usage (household_id, created_at);

CREATE TABLE extraction (
  id UUID PRIMARY KEY,
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  document_id UUID NOT NULL,
  version INT NOT NULL CHECK (version >= 1),
  extractor TEXT NOT NULL CHECK (extractor ~ '^(ofx|qif|csv|template|claude_vision)[:@a-z0-9_.-]*$'),
  status TEXT NOT NULL CHECK (status IN ('auto', 'needs_review', 'confirmed', 'rejected', 'failed')),
  -- The rows and balances read, as the preview shows them. Plain JSON like the ledger's own
  -- rows (the API, which holds no key, renders it); full account numbers are never in it.
  result JSONB CHECK (result IS NULL OR jsonb_typeof(result) = 'object'),
  checks JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(checks) = 'object'),  -- verdicts and counts only
  error_code TEXT CHECK (error_code IS NULL OR error_code ~ '^[a-z_]+$'),
  llm_usage_id UUID,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  decided_by TEXT,
  decided_at TIMESTAMPTZ,
  UNIQUE (id, household_id),
  UNIQUE (document_id, version),
  CHECK (status <> 'failed' OR error_code IS NOT NULL),
  FOREIGN KEY (document_id, household_id) REFERENCES document(id, household_id) ON DELETE CASCADE,
  FOREIGN KEY (llm_usage_id, household_id) REFERENCES llm_usage(id, household_id)
);

-- Saved CSV column mappings, keyed by the header signature (labels only, no data).
CREATE TABLE import_profile (
  id UUID PRIMARY KEY,
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  header_signature TEXT NOT NULL CHECK (header_signature ~ '^[0-9a-f]{32}$'),
  mapping JSONB NOT NULL CHECK (jsonb_typeof(mapping) = 'object'),
  created_by TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (household_id, header_signature)
);

-- One upload's way from preview to the ledger (§3.1). `seq` orders committed batches on their
-- file connection; the file adapter's cursor is the last seq it read.
CREATE TABLE import_batch (
  id UUID PRIMARY KEY,
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  document_id UUID,  -- set by the worker once the sealed upload is stored (§3.2)
  intake_id UUID UNIQUE,  -- the upload sealed to the worker's intake key, until it is stored
  extraction_id UUID,
  connection_id UUID,
  status TEXT NOT NULL CHECK (status IN (
    'parsing', 'needs_input', 'extracting', 'ready', 'committed', 'discarded', 'failed', 'undone')),
  needs TEXT CHECK (needs IS NULL OR needs IN ('date_format', 'mapping', 'unknown_pdf', 'accounts')),
  captured_via TEXT NOT NULL DEFAULT 'upload' CHECK (captured_via IN ('upload', 'share_sheet', 'console')),
  seq BIGINT CHECK (seq IS NULL OR seq >= 1),
  format TEXT NOT NULL CHECK (format IN ('pdf', 'ofx', 'qif', 'csv')),
  parser TEXT,
  institution_id UUID REFERENCES institution(id),
  person_id UUID,
  options JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(options) = 'object'),  -- answers: ids and codes only
  counts JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(counts) = 'object'),
  checks_ok BOOLEAN,
  error_code TEXT CHECK (error_code IS NULL OR error_code ~ '^[a-z_]+$'),
  period_from DATE,
  period_to DATE,
  created_by TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  committed_by TEXT,
  committed_at TIMESTAMPTZ,
  undone_at TIMESTAMPTZ,
  duplicate_of UUID,  -- the earlier import of the same file (error_code 'duplicate_file')
  UNIQUE (id, household_id),
  UNIQUE (connection_id, seq),
  CHECK ((status IN ('committed', 'undone')) = (committed_at IS NOT NULL)),
  CHECK ((committed_at IS NULL) = (seq IS NULL)),
  CHECK ((status = 'undone') = (undone_at IS NOT NULL)),
  FOREIGN KEY (document_id, household_id) REFERENCES document(id, household_id),
  FOREIGN KEY (extraction_id, household_id) REFERENCES extraction(id, household_id),
  FOREIGN KEY (connection_id, household_id) REFERENCES connection(id, household_id) ON DELETE SET NULL (connection_id),
  FOREIGN KEY (person_id, household_id) REFERENCES person(id, household_id)
);
CREATE INDEX import_batch_recent ON import_batch (household_id, created_at DESC);
ALTER TABLE import_batch ADD FOREIGN KEY (duplicate_of, household_id)
  REFERENCES import_batch(id, household_id) ON DELETE SET NULL (duplicate_of);

-- One statement-import route per (household, institution, person) (§3.6, Q6).
CREATE UNIQUE INDEX connection_file_route ON connection (household_id, institution_id, person_id)
  NULLS NOT DISTINCT WHERE adapter = 'file';

DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['document', 'llm_usage', 'extraction', 'import_profile', 'import_batch'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format($p$CREATE POLICY hh_isolation ON %I
                     USING (household_id = app_household())
                     WITH CHECK (household_id = app_household())$p$, t);
  END LOOP;
END $$;

-- ───────────── the worker's intake key (§3.2 as built). The API holds no KEK, so it seals each
-- upload to this X25519 public key; only the worker, which derives the private key from the KEK,
-- can open it, re-seal it under the household's data key and parse it. System table, no data.
CREATE TABLE intake_key (
  version INT PRIMARY KEY CHECK (version >= 1),
  public_key BYTEA NOT NULL CHECK (length(public_key) = 32),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Raw records remember the import that brought them, so an import can be undone (§3.1).
ALTER TABLE raw_record ADD COLUMN import_batch_id UUID;
CREATE INDEX raw_record_import_batch ON raw_record (import_batch_id) WHERE import_batch_id IS NOT NULL;

-- ───────────── links: a keyed hash of the full account number maps the next file silently;
-- the number itself is never stored (§3.6).
ALTER TABLE provider_account_link ADD COLUMN account_number_hmac TEXT
  CHECK (account_number_hmac IS NULL OR account_number_hmac ~ '^[0-9a-f]{64}$');
CREATE INDEX provider_account_link_number ON provider_account_link (household_id, account_number_hmac)
  WHERE account_number_hmac IS NOT NULL;

-- ───────────── sync runs started by a commit
ALTER TABLE sync_run DROP CONSTRAINT sync_run_trigger_check,
  ADD CONSTRAINT sync_run_trigger_check
    CHECK (trigger IN ('scheduled', 'manual', 'app_open', 'repair', 'webhook', 'import'));

-- ───────────── consent for sending one document to Claude (§3.8)
ALTER TABLE consent DROP CONSTRAINT consent_kind_known,
  ADD CONSTRAINT consent_kind_known CHECK (kind IN (
    'account_access', 'ai_access', 'ai_memory', 'email_ingest', 'advisor_share',
    'llm_document_extraction'));

-- ───────────── void instead of delete (§3.1 undo, §3.9 manual void). Raw records stay.
ALTER TABLE txn ADD COLUMN voided_at TIMESTAMPTZ,
  ADD COLUMN void_reason TEXT CHECK (void_reason IS NULL OR void_reason IN ('import_undone', 'manual_void')),
  ADD CONSTRAINT txn_void_reason CHECK ((voided_at IS NULL) = (void_reason IS NULL));

CREATE OR REPLACE VIEW txn_current WITH (security_invoker = true) AS
  SELECT t.* FROM txn t
  WHERE t.superseded_by IS NULL
    AND t.voided_at IS NULL
    AND NOT EXISTS (SELECT 1 FROM txn_duplicate_review d
                    WHERE d.txn_id = t.id AND d.status IN ('pending', 'confirmed'));

-- ───────────── manual balance corrections (§3.9): a manual balance for a day can be observed
-- again (a correction) without overwriting the first; the latest ingested_at wins. Provider and
-- file balances keep their one-row-per-(account, as_of, source) idempotency.
ALTER TABLE balance_observation DROP CONSTRAINT balance_observation_pkey,
  DROP CONSTRAINT balance_observation_id_key,
  ADD PRIMARY KEY (id);
-- An undone import voids its statement balances (§3.1); a voided row no longer holds the slot, so
-- importing the statement again records it again.
ALTER TABLE balance_observation ADD COLUMN voided_at TIMESTAMPTZ;
CREATE UNIQUE INDEX balance_observation_reported ON balance_observation (account_id, as_of, source)
  WHERE source <> 'manual' AND voided_at IS NULL;
CREATE INDEX balance_observation_latest ON balance_observation (account_id, as_of DESC, ingested_at DESC);

GRANT SELECT, INSERT, UPDATE ON document, extraction, import_batch TO dg_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON import_profile TO dg_app;
GRANT SELECT, INSERT ON llm_usage TO dg_app;
GRANT SELECT, INSERT ON intake_key TO dg_app;
GRANT UPDATE (voided_at) ON balance_observation TO dg_app;
-- The scheduler skips statement-import routes (they sync on commit).
GRANT SELECT (adapter) ON connection TO dg_sched;

-- dg_ops (console operator pages): statement-import and Claude-reading counts and spend this
-- month, as totals only. Column grants leave out household_id and everything about the file.
GRANT SELECT (status, format, error_code, created_at) ON import_batch TO dg_ops;
CREATE POLICY ops_read ON import_batch FOR SELECT TO dg_ops USING (true);
GRANT SELECT (model, input_tokens, output_tokens, cost_micros, created_at) ON llm_usage TO dg_ops;
CREATE POLICY ops_read ON llm_usage FOR SELECT TO dg_ops USING (true);
