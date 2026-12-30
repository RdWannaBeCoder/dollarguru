-- 0012_categorization (docs/specs/M1.8.md §5): transfers, rules and automatic categories.
--
-- What each transaction's wording says (`txn_enrichment`), who or what decided a category
-- (`txn_annotation.step`, `reason`), one row per action a person takes (`ledger_edit`), Claude's
-- cached answers (`category_suggestion`, filled from PR 2), and the life of a transfer link.
-- No new database role.

-- ───────────── one action by a person, over one or many transactions (activity log, undo)
CREATE TABLE ledger_edit (
  id UUID PRIMARY KEY,
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  actor TEXT NOT NULL,
  action TEXT NOT NULL CHECK (action ~ '^[a-z_]{1,40}$'),
  detail JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(detail) = 'object'),  -- ids, codes and counts only
  undoes UUID,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (id, household_id),
  UNIQUE (undoes),
  FOREIGN KEY (undoes, household_id) REFERENCES ledger_edit(id, household_id)
);
CREATE INDEX ledger_edit_recent ON ledger_edit (household_id, created_at DESC, id);

-- ───────────── who decided a version, and why
-- The default is 'person': a writer that does not say who decided is never overwritten by the
-- engine, and blocks an import undo. The engine always names its step.
ALTER TABLE txn_annotation
  ADD COLUMN step TEXT NOT NULL DEFAULT 'person' CHECK (step IN (
    'person', 'transfer', 'rule', 'wording', 'merchant', 'provider', 'claude', 'none')),
  ADD COLUMN reason TEXT,
  ADD COLUMN needs_review BOOLEAN NOT NULL DEFAULT false,
  ADD COLUMN engine_version TEXT,
  ADD COLUMN inputs_hash TEXT,
  ADD COLUMN edit_id UUID,
  ADD CONSTRAINT txn_annotation_engine CHECK ((engine_version IS NULL) = (inputs_hash IS NULL)),
  ADD CONSTRAINT txn_annotation_edit_fkey
    FOREIGN KEY (edit_id, household_id) REFERENCES ledger_edit(id, household_id);
CREATE INDEX txn_annotation_edit ON txn_annotation (edit_id) WHERE edit_id IS NOT NULL;

-- ───────────── what the wording says: a rebuildable read of raw records and refdata, 1:1
CREATE TABLE txn_enrichment (
  txn_id UUID PRIMARY KEY,
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  -- from the provider (written when a raw record is projected)
  bank_description TEXT,
  provider_merchant TEXT,
  provider_category TEXT,
  provider_confidence TEXT,
  -- from our engines (written by ledger:classify)
  merchant_key TEXT CHECK (merchant_key IS NULL OR merchant_key ~ '^(sys|name):.+$'),
  merchant_name TEXT,
  engine_version TEXT,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK ((merchant_key IS NULL) = (merchant_name IS NULL)),
  FOREIGN KEY (txn_id, household_id) REFERENCES txn(id, household_id) ON DELETE CASCADE
);
CREATE INDEX txn_enrichment_merchant ON txn_enrichment (household_id, merchant_key)
  WHERE merchant_key IS NOT NULL;

-- ───────────── Claude's answers, cached per household (PR 2; nothing writes it yet)
CREATE TABLE category_suggestion (
  id UUID PRIMARY KEY,
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  descriptor TEXT NOT NULL,       -- the cleaned description that was sent
  direction TEXT NOT NULL CHECK (direction IN ('in', 'out')),
  account_kind account_kind NOT NULL,
  model TEXT NOT NULL,
  taxonomy_version TEXT NOT NULL,
  category_id UUID REFERENCES category(id),  -- NULL: the answer was "unsure"
  llm_usage_id UUID,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (household_id, descriptor, direction, account_kind, model, taxonomy_version),
  FOREIGN KEY (llm_usage_id, household_id) REFERENCES llm_usage(id, household_id)
);
-- The same guard as a split's category: a system category or one of the same household.
CREATE TRIGGER category_suggestion_category_check
  BEFORE INSERT OR UPDATE OF category_id ON category_suggestion
  FOR EACH ROW WHEN (NEW.category_id IS NOT NULL) EXECUTE FUNCTION txn_split_category_check();

DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['ledger_edit', 'txn_enrichment', 'category_suggestion'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format($p$CREATE POLICY hh_isolation ON %I
                     USING (household_id = app_household())
                     WITH CHECK (household_id = app_household())$p$, t);
  END LOOP;
END $$;

-- ───────────── transfer links have a life: suggested, linked, rejected by a person, broken by a
-- change at the bank. A row is in at most one *linked* pair; the other states are history.
ALTER TABLE transfer_link
  DROP CONSTRAINT transfer_link_out_txn_id_key,
  DROP CONSTRAINT transfer_link_in_txn_id_key,
  ADD COLUMN status TEXT NOT NULL DEFAULT 'linked'
    CHECK (status IN ('linked', 'suggested', 'rejected', 'broken')),
  ADD COLUMN engine_version TEXT,
  ADD COLUMN fx_rate NUMERIC(18,10) CHECK (fx_rate IS NULL OR fx_rate > 0),
  ADD COLUMN decided_by TEXT,
  ADD COLUMN decided_at TIMESTAMPTZ,
  ADD COLUMN created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  ADD CONSTRAINT transfer_link_decided CHECK (status <> 'rejected' OR decided_at IS NOT NULL);
CREATE UNIQUE INDEX transfer_link_out_linked ON transfer_link (out_txn_id) WHERE status = 'linked';
CREATE UNIQUE INDEX transfer_link_in_linked ON transfer_link (in_txn_id) WHERE status = 'linked';
CREATE UNIQUE INDEX transfer_link_pair ON transfer_link (out_txn_id, in_txn_id)
  WHERE status <> 'broken';
CREATE INDEX transfer_link_in ON transfer_link (in_txn_id);

-- ───────────── rules a person can name, order and dismiss
ALTER TABLE rule DROP CONSTRAINT rule_status_check,
  ADD CONSTRAINT rule_status_check
    CHECK (status IN ('proposed', 'active', 'disabled', 'dismissed')),
  ADD COLUMN name TEXT CHECK (name IS NULL OR length(name) BETWEEN 1 AND 80),
  ADD COLUMN created_by TEXT,
  ADD COLUMN created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  ADD COLUMN updated_at TIMESTAMPTZ NOT NULL DEFAULT now();
CREATE INDEX rule_order ON rule (household_id, priority, id) WHERE status = 'active';

-- ───────────── Claude suggestions: consent, spend and a per-account opt-out (PR 2)
ALTER TABLE consent DROP CONSTRAINT consent_kind_known,
  ADD CONSTRAINT consent_kind_known CHECK (kind IN (
    'account_access', 'ai_access', 'ai_memory', 'email_ingest', 'advisor_share',
    'llm_document_extraction', 'llm_categorization'));
ALTER TABLE llm_usage DROP CONSTRAINT llm_usage_purpose_check,
  ADD CONSTRAINT llm_usage_purpose_check
    CHECK (purpose IN ('statement_extraction', 'categorization'));
ALTER TABLE account ADD COLUMN ai_excluded BOOLEAN NOT NULL DEFAULT false;

-- ───────────── reading a household's transactions by date (classify, and search in PR 2)
CREATE INDEX txn_household_day ON txn (household_id, posted_on DESC, id);

GRANT SELECT, INSERT ON ledger_edit TO dg_app;
GRANT SELECT, INSERT, UPDATE ON txn_enrichment TO dg_app;
GRANT SELECT, INSERT ON category_suggestion TO dg_app;
