-- DollarGuru · starter DDL for Phase 0–1 core (PostgreSQL 17)
-- Source of truth for intent: docs/01-domain-model.md. Claude Code converts this into Alembic migrations (M0.3).
-- Conventions: uuid v7 ids (app-generated); money = BIGINT minor units + CHAR(3) currency; timestamptz in UTC;
-- every user-data table has household_id + RLS; provenance columns on financial facts.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ───────────── enums (extend with ALTER TYPE ... ADD VALUE; never reorder)
CREATE TYPE certainty      AS ENUM ('verified','reported','estimated','user_asserted');
CREATE TYPE data_source    AS ENUM ('plaid','questrade_api','wealthsimple','file_import','email','wallet_tap','document','manual','derived','flinks','snaptrade','financekit');
CREATE TYPE member_role    AS ENUM ('owner','adult','viewer','advisor');
CREATE TYPE account_kind   AS ENUM ('depository','credit_card','line_of_credit','loan','mortgage','investment','fixed_income_holder','property','cash','other_asset','other_liability');
CREATE TYPE registered_plan AS ENUM ('RRSP','SPOUSAL_RRSP','TFSA','FHSA','RESP','RDSP','LIRA','RRIF','LIF','DPSP','401K','IRA','ROTH_IRA','HSA','529');
CREATE TYPE visibility     AS ENUM ('shared','private');
CREATE TYPE conn_status    AS ENUM ('healthy','degraded','needs_reauth','broken','disabled');
CREATE TYPE txn_kind       AS ENUM ('spend','income','transfer','fee','interest','dividend','refund','investment_contribution','debt_principal','debt_interest','tax_payment','adjustment');
CREATE TYPE category_group AS ENUM ('income','essential','discretionary','savings','debt','transfer','business');
CREATE TYPE severity       AS ENUM ('info','opportunity','warning','urgent');

-- ───────────── platform
CREATE TABLE currency (code CHAR(3) PRIMARY KEY, minor_units SMALLINT NOT NULL CHECK (minor_units BETWEEN 0 AND 4));

CREATE TABLE fx_rate (
  base CHAR(3) NOT NULL REFERENCES currency, quote CHAR(3) NOT NULL REFERENCES currency,
  as_of DATE NOT NULL, rate NUMERIC(18,10) NOT NULL CHECK (rate > 0),
  source TEXT NOT NULL,             -- 'boc_valet' | 'provider' | 'manual'
  fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (base, quote, as_of, source));

CREATE TABLE rule_set_version (
  id UUID PRIMARY KEY, jurisdiction TEXT NOT NULL, tax_year SMALLINT NOT NULL, version TEXT NOT NULL,
  effective_from DATE NOT NULL, content_hash TEXT NOT NULL, content JSONB NOT NULL, source_citations JSONB NOT NULL,
  activated_at TIMESTAMPTZ, UNIQUE (jurisdiction, tax_year, version));

-- ───────────── identity & household
CREATE TABLE app_user (
  id UUID PRIMARY KEY, apple_sub TEXT UNIQUE, email TEXT, locale TEXT NOT NULL DEFAULT 'en-CA',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now());

CREATE TABLE household (
  id UUID PRIMARY KEY, name TEXT NOT NULL, base_currency CHAR(3) NOT NULL DEFAULT 'CAD' REFERENCES currency,
  home_jurisdiction TEXT NOT NULL DEFAULT 'CA-ON', created_at TIMESTAMPTZ NOT NULL DEFAULT now());

CREATE TABLE person (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  display_name TEXT NOT NULL, birth_date DATE, user_id UUID REFERENCES app_user,
  relationship TEXT NOT NULL CHECK (relationship IN ('self','partner','child','other')),
  is_tax_filer BOOLEAN NOT NULL DEFAULT false);

CREATE TABLE membership (
  user_id UUID NOT NULL REFERENCES app_user, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  role member_role NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (user_id, household_id));

CREATE TABLE consent (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  person_id UUID REFERENCES person, kind TEXT NOT NULL, scope JSONB NOT NULL DEFAULT '{}',
  granted_at TIMESTAMPTZ NOT NULL DEFAULT now(), revoked_at TIMESTAMPTZ);

-- ───────────── connectivity
CREATE TABLE institution (
  id UUID PRIMARY KEY, name TEXT NOT NULL, country CHAR(2) NOT NULL, kind TEXT NOT NULL,
  routing JSONB NOT NULL DEFAULT '[]',   -- ordered adapter preferences, e.g. ["plaid","file"]
  meta JSONB NOT NULL DEFAULT '{}');

CREATE TABLE connection (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  institution_id UUID REFERENCES institution, adapter TEXT NOT NULL, status conn_status NOT NULL DEFAULT 'healthy',
  credential_ref TEXT,                    -- opaque key into SecretStore; never a secret itself
  cursor TEXT, last_success_at TIMESTAMPTZ, last_error_code TEXT, consent_id UUID REFERENCES consent,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now());

CREATE TABLE sync_run (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  connection_id UUID NOT NULL REFERENCES connection ON DELETE CASCADE,
  started_at TIMESTAMPTZ NOT NULL, finished_at TIMESTAMPTZ, outcome TEXT, counts JSONB, cursor_before TEXT, cursor_after TEXT, error_detail TEXT);

CREATE TABLE raw_record (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  connection_id UUID NOT NULL REFERENCES connection ON DELETE CASCADE, sync_run_id UUID REFERENCES sync_run,
  kind TEXT NOT NULL, external_id TEXT NOT NULL, payload_enc BYTEA NOT NULL, payload_hash TEXT NOT NULL,
  received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (connection_id, kind, external_id, payload_hash));          -- idempotent ingest (INV-04)

-- ───────────── ledger
CREATE TABLE account (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  name TEXT NOT NULL, nickname TEXT, kind account_kind NOT NULL, subtype TEXT, registered_plan registered_plan,
  currency CHAR(3) NOT NULL REFERENCES currency, jurisdiction TEXT NOT NULL DEFAULT 'CA',
  institution_id UUID REFERENCES institution, visibility visibility NOT NULL DEFAULT 'shared',
  is_business BOOLEAN NOT NULL DEFAULT false, opened_on DATE, closed_on DATE,
  status TEXT NOT NULL DEFAULT 'active', created_at TIMESTAMPTZ NOT NULL DEFAULT now());

CREATE TABLE account_ownership (
  account_id UUID NOT NULL REFERENCES account ON DELETE CASCADE, person_id UUID NOT NULL REFERENCES person,
  household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  share_bps INT NOT NULL CHECK (share_bps BETWEEN 1 AND 10000), PRIMARY KEY (account_id, person_id));

CREATE TABLE provider_account_link (
  connection_id UUID NOT NULL REFERENCES connection ON DELETE CASCADE, external_account_id TEXT NOT NULL,
  account_id UUID NOT NULL REFERENCES account ON DELETE CASCADE, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  mask TEXT, first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (connection_id, external_account_id));

CREATE TABLE category (
  id UUID PRIMARY KEY, household_id UUID REFERENCES household ON DELETE CASCADE,   -- NULL = system taxonomy
  parent_id UUID REFERENCES category, name TEXT NOT NULL, grp category_group NOT NULL, tax_hint TEXT,
  archived BOOLEAN NOT NULL DEFAULT false);

CREATE TABLE merchant (
  id UUID PRIMARY KEY, canonical_name TEXT NOT NULL, aliases TEXT[] NOT NULL DEFAULT '{}', mcc TEXT,
  website TEXT, default_category_id UUID REFERENCES category, is_subscription_capable BOOLEAN NOT NULL DEFAULT false);

CREATE TABLE txn (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  account_id UUID NOT NULL REFERENCES account ON DELETE CASCADE,
  posted_on DATE, authorized_at TIMESTAMPTZ,
  amount_minor BIGINT NOT NULL, currency CHAR(3) NOT NULL REFERENCES currency,
  orig_amount_minor BIGINT, orig_currency CHAR(3) REFERENCES currency, fx_rate NUMERIC(18,10), fx_source TEXT,
  description_raw TEXT NOT NULL, description_clean TEXT, merchant_id UUID REFERENCES merchant,
  kind txn_kind NOT NULL DEFAULT 'spend', dedupe_key TEXT NOT NULL,
  source data_source NOT NULL, source_ref TEXT, certainty certainty NOT NULL DEFAULT 'reported',
  raw_record_ids UUID[] NOT NULL DEFAULT '{}', superseded_by UUID REFERENCES txn,
  updated_seq BIGINT NOT NULL DEFAULT 0, created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE INDEX txn_account_date ON txn (account_id, posted_on DESC);
CREATE INDEX txn_dedupe ON txn (household_id, dedupe_key);

CREATE TABLE txn_annotation (                              -- append-only versions (ADR-005)
  txn_id UUID NOT NULL REFERENCES txn ON DELETE CASCADE, version INT NOT NULL,
  household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  note TEXT, tags TEXT[] NOT NULL DEFAULT '{}', is_excluded BOOLEAN NOT NULL DEFAULT false,
  business_flag BOOLEAN NOT NULL DEFAULT false, property_id UUID, tax_relevance TEXT,
  author TEXT NOT NULL,                                     -- 'user:<id>' | 'rule:<id>' | 'model:<name>' | 'agent:<session>'
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (txn_id, version));

CREATE TABLE txn_split (
  txn_id UUID NOT NULL, version INT NOT NULL, line SMALLINT NOT NULL,
  household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  category_id UUID NOT NULL REFERENCES category, amount_minor BIGINT NOT NULL, person_id UUID REFERENCES person, memo TEXT,
  PRIMARY KEY (txn_id, version, line), FOREIGN KEY (txn_id, version) REFERENCES txn_annotation ON DELETE CASCADE);
-- INV-01 (splits sum to txn amount) enforced by a DEFERRABLE constraint trigger; see migration M0.3/M1.8.

CREATE TABLE transfer_link (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  out_txn_id UUID NOT NULL UNIQUE REFERENCES txn, in_txn_id UUID NOT NULL UNIQUE REFERENCES txn,
  method TEXT NOT NULL, confidence NUMERIC(4,3) NOT NULL);

CREATE TABLE rule (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  priority INT NOT NULL, conditions JSONB NOT NULL, actions JSONB NOT NULL,
  origin TEXT NOT NULL CHECK (origin IN ('user','learned','agent_suggested')),
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('proposed','active','disabled')),
  hit_count INT NOT NULL DEFAULT 0, last_hit_at TIMESTAMPTZ);

CREATE TABLE balance_observation (
  account_id UUID NOT NULL REFERENCES account ON DELETE CASCADE, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  as_of TIMESTAMPTZ NOT NULL, current_minor BIGINT NOT NULL, available_minor BIGINT, limit_minor BIGINT,
  currency CHAR(3) NOT NULL REFERENCES currency, source data_source NOT NULL, certainty certainty NOT NULL,
  PRIMARY KEY (account_id, as_of, source));

-- ───────────── intelligence (Phase 1 subset)
CREATE TABLE financial_event (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  kind TEXT NOT NULL, due_on DATE, subject_kind TEXT, subject_id UUID, payload JSONB NOT NULL DEFAULT '{}',
  source_engine TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'upcoming', created_at TIMESTAMPTZ NOT NULL DEFAULT now());

CREATE TABLE insight (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  event_ids UUID[] NOT NULL DEFAULT '{}', detector TEXT NOT NULL, severity severity NOT NULL,
  value_estimate_minor BIGINT, value_currency CHAR(3), confidence NUMERIC(4,3),
  title TEXT NOT NULL, body_md TEXT NOT NULL, facts JSONB NOT NULL,
  status TEXT NOT NULL DEFAULT 'new', dedupe_key TEXT NOT NULL, expires_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(), UNIQUE (household_id, dedupe_key));

CREATE TABLE notification (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  user_id UUID NOT NULL REFERENCES app_user, insight_id UUID REFERENCES insight, channel TEXT NOT NULL,
  scheduled_for TIMESTAMPTZ NOT NULL, sent_at TIMESTAMPTZ, opened_at TIMESTAMPTZ, suppressed_reason TEXT);

-- ───────────── platform: audit + outbox
CREATE TABLE audit_log (
  id BIGSERIAL PRIMARY KEY, household_id UUID, actor TEXT NOT NULL, action TEXT NOT NULL,
  target_kind TEXT, target_id TEXT, before_hash TEXT, after_hash TEXT, meta JSONB,
  prev_hash TEXT, row_hash TEXT NOT NULL, at TIMESTAMPTZ NOT NULL DEFAULT now());

CREATE TABLE outbox_event (
  id BIGSERIAL PRIMARY KEY, household_id UUID, aggregate TEXT NOT NULL, aggregate_id UUID, type TEXT NOT NULL,
  payload JSONB NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), processed_at TIMESTAMPTZ);
CREATE INDEX outbox_unprocessed ON outbox_event (id) WHERE processed_at IS NULL;

-- ───────────── row-level security (repeat for every table with household_id)
-- App sets: SELECT set_config('app.household_id', '<uuid>', true) at the start of each transaction.
DO $$ DECLARE t TEXT; BEGIN
  FOR t IN SELECT table_name FROM information_schema.columns
           WHERE column_name = 'household_id' AND table_schema = 'public' AND table_name <> 'household'
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format($p$CREATE POLICY hh_isolation ON %I
                     USING (household_id = current_setting('app.household_id', true)::uuid)
                     WITH CHECK (household_id = current_setting('app.household_id', true)::uuid)$p$, t);
  END LOOP; END $$;
-- Note: category/merchant system rows (household_id NULL) need a policy that also allows NULL for SELECT.
