-- DollarGuru · migration 0001_core (M0.3, docs/specs/M0.3.md)
-- Phase 0–1 core from docs/schema/001_core.sql with fixes F1–F13 of the spec, plus email_route
-- (ADR-022) and outbox_delivery. Runs as dg_owner. Roles dg_app and dg_dispatcher must exist
-- (infra/postgres/roles.sql). This file never changes after it ships: write a new migration.
--
-- Conventions: uuid v7 ids (app-generated); money = BIGINT minor units + CHAR(3) currency;
-- timestamptz in UTC; every user-data table has household_id + forced RLS; provenance columns
-- on financial facts; foreign keys between household tables carry household_id (F6).

-- F13: one timezone for every session of this database. "Today" is still computed in the
-- household's zone in Python (core.clock).
DO $$ BEGIN EXECUTE format('ALTER DATABASE %I SET timezone = %L', current_database(), 'UTC'); END $$;
SET timezone = 'UTC';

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
CREATE TYPE email_route_kind   AS ENUM ('forwarding','imap_pull');
CREATE TYPE email_route_status AS ENUM ('pending_verification','active','paused','revoked');

-- ───────────── session helpers (F5)
-- After a transaction-local set_config, a pooled connection reads the setting back as '' (not
-- NULL), and ''::uuid raises. NULLIF turns "unset" into NULL, which matches no row.
CREATE FUNCTION app_household() RETURNS uuid LANGUAGE sql STABLE PARALLEL SAFE AS
  $$ SELECT NULLIF(current_setting('app.household_id', true), '')::uuid $$;
CREATE FUNCTION app_user_id() RETURNS uuid LANGUAGE sql STABLE PARALLEL SAFE AS
  $$ SELECT NULLIF(current_setting('app.user_id', true), '')::uuid $$;

-- ───────────── platform (global reference data: no household_id, app reads only)
CREATE TABLE currency (code CHAR(3) PRIMARY KEY, minor_units SMALLINT NOT NULL CHECK (minor_units BETWEEN 0 AND 4));

CREATE TABLE fx_rate (
  base CHAR(3) NOT NULL REFERENCES currency, quote CHAR(3) NOT NULL REFERENCES currency,
  as_of DATE NOT NULL, rate NUMERIC(18,10) NOT NULL CHECK (rate > 0),
  source TEXT NOT NULL CHECK (source IN ('boc_valet','provider','manual')),
  fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (base <> quote),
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
  is_tax_filer BOOLEAN NOT NULL DEFAULT false,
  UNIQUE (id, household_id));

CREATE TABLE membership (
  user_id UUID NOT NULL REFERENCES app_user, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  role member_role NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (user_id, household_id));

CREATE TABLE consent (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  person_id UUID, kind TEXT NOT NULL, scope JSONB NOT NULL DEFAULT '{}',
  granted_at TIMESTAMPTZ NOT NULL DEFAULT now(), revoked_at TIMESTAMPTZ,
  UNIQUE (id, household_id),
  FOREIGN KEY (person_id, household_id) REFERENCES person (id, household_id));

-- ───────────── connectivity
CREATE TABLE institution (
  id UUID PRIMARY KEY, name TEXT NOT NULL, country CHAR(2) NOT NULL, kind TEXT NOT NULL,
  routing JSONB NOT NULL DEFAULT '[]',   -- ordered adapter preferences, e.g. ["plaid","file"]
  meta JSONB NOT NULL DEFAULT '{}');

-- F11: person_id says whose login (or, for adapter 'wallet', whose iPhone) a connection is.
CREATE TABLE connection (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  institution_id UUID REFERENCES institution, person_id UUID,
  adapter TEXT NOT NULL, status conn_status NOT NULL DEFAULT 'healthy',
  credential_ref TEXT,                    -- opaque key into SecretStore; never a secret itself
  cursor TEXT, last_success_at TIMESTAMPTZ, last_error_code TEXT, consent_id UUID,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (id, household_id),
  FOREIGN KEY (person_id, household_id)  REFERENCES person (id, household_id),
  FOREIGN KEY (consent_id, household_id) REFERENCES consent (id, household_id));

CREATE TABLE sync_run (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  connection_id UUID NOT NULL,
  started_at TIMESTAMPTZ NOT NULL, finished_at TIMESTAMPTZ, outcome TEXT, counts JSONB, cursor_before TEXT, cursor_after TEXT, error_detail TEXT,
  UNIQUE (id, household_id),
  FOREIGN KEY (connection_id, household_id) REFERENCES connection (id, household_id) ON DELETE CASCADE);

-- Append-only (ADR-005, F9). kind examples: 'transaction', 'balance', 'wallet_tap', 'email_alert'.
CREATE TABLE raw_record (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  connection_id UUID NOT NULL, sync_run_id UUID,
  kind TEXT NOT NULL, external_id TEXT NOT NULL, payload_enc BYTEA NOT NULL, payload_hash TEXT NOT NULL,
  received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (connection_id, kind, external_id, payload_hash),          -- idempotent ingest (INV-04)
  FOREIGN KEY (connection_id, household_id) REFERENCES connection (id, household_id) ON DELETE CASCADE,
  FOREIGN KEY (sync_run_id, household_id)   REFERENCES sync_run (id, household_id));

-- ───────────── ledger
CREATE TABLE account (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  name TEXT NOT NULL, nickname TEXT, kind account_kind NOT NULL, subtype TEXT, registered_plan registered_plan,
  currency CHAR(3) NOT NULL REFERENCES currency, jurisdiction TEXT NOT NULL DEFAULT 'CA',
  institution_id UUID REFERENCES institution, visibility visibility NOT NULL DEFAULT 'shared',
  is_business BOOLEAN NOT NULL DEFAULT false, opened_on DATE, closed_on DATE,
  status TEXT NOT NULL DEFAULT 'active', created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (id, household_id));

CREATE TABLE account_ownership (
  account_id UUID NOT NULL, person_id UUID NOT NULL,
  household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  share_bps INT NOT NULL CHECK (share_bps BETWEEN 1 AND 10000), PRIMARY KEY (account_id, person_id),
  FOREIGN KEY (account_id, household_id) REFERENCES account (id, household_id) ON DELETE CASCADE,
  FOREIGN KEY (person_id, household_id)  REFERENCES person (id, household_id));

CREATE TABLE provider_account_link (
  connection_id UUID NOT NULL, external_account_id TEXT NOT NULL,
  account_id UUID NOT NULL, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  mask TEXT, first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (connection_id, external_account_id),
  FOREIGN KEY (connection_id, household_id) REFERENCES connection (id, household_id) ON DELETE CASCADE,
  FOREIGN KEY (account_id, household_id)    REFERENCES account (id, household_id) ON DELETE CASCADE);

-- household_id NULL = system taxonomy, visible to every household (F1).
CREATE TABLE category (
  id UUID PRIMARY KEY, household_id UUID REFERENCES household ON DELETE CASCADE,
  parent_id UUID REFERENCES category, name TEXT NOT NULL, grp category_group NOT NULL, tax_hint TEXT,
  archived BOOLEAN NOT NULL DEFAULT false);

CREATE TABLE merchant (
  id UUID PRIMARY KEY, canonical_name TEXT NOT NULL, aliases TEXT[] NOT NULL DEFAULT '{}', mcc TEXT,
  website TEXT, default_category_id UUID REFERENCES category, is_subscription_capable BOOLEAN NOT NULL DEFAULT false);

-- F7: observed_at (when the source says it happened / was reported) and ingested_at (when we
-- received the raw record) complete the provenance of core.provenance.Provenance.
CREATE TABLE txn (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  account_id UUID NOT NULL,
  posted_on DATE, authorized_at TIMESTAMPTZ,
  amount_minor BIGINT NOT NULL, currency CHAR(3) NOT NULL REFERENCES currency,
  orig_amount_minor BIGINT, orig_currency CHAR(3) REFERENCES currency, fx_rate NUMERIC(18,10), fx_source TEXT,
  description_raw TEXT NOT NULL, description_clean TEXT, merchant_id UUID REFERENCES merchant,
  kind txn_kind NOT NULL DEFAULT 'spend', dedupe_key TEXT NOT NULL,
  source data_source NOT NULL, source_ref TEXT, certainty certainty NOT NULL DEFAULT 'reported',
  observed_at TIMESTAMPTZ NOT NULL, ingested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  raw_record_ids UUID[] NOT NULL DEFAULT '{}', superseded_by UUID,
  updated_seq BIGINT NOT NULL DEFAULT 0, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (id, household_id),
  CHECK (source IN ('manual','derived') OR source_ref IS NOT NULL),
  CHECK ((orig_amount_minor IS NULL) = (orig_currency IS NULL)),
  FOREIGN KEY (account_id, household_id)    REFERENCES account (id, household_id) ON DELETE CASCADE,
  FOREIGN KEY (superseded_by, household_id) REFERENCES txn (id, household_id));
CREATE INDEX txn_account_date ON txn (account_id, posted_on DESC);
CREATE INDEX txn_dedupe ON txn (household_id, dedupe_key);

CREATE TABLE txn_annotation (                              -- append-only versions (ADR-005)
  txn_id UUID NOT NULL, version INT NOT NULL,
  household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  note TEXT, tags TEXT[] NOT NULL DEFAULT '{}', is_excluded BOOLEAN NOT NULL DEFAULT false,
  business_flag BOOLEAN NOT NULL DEFAULT false, property_id UUID, tax_relevance TEXT,
  author TEXT NOT NULL,                                     -- 'user:<id>' | 'rule:<id>' | 'model:<name>' | 'agent:<session>'
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (txn_id, version),
  UNIQUE (txn_id, version, household_id),
  FOREIGN KEY (txn_id, household_id) REFERENCES txn (id, household_id) ON DELETE CASCADE);

CREATE TABLE txn_split (
  txn_id UUID NOT NULL, version INT NOT NULL, line SMALLINT NOT NULL,
  household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  category_id UUID NOT NULL REFERENCES category, amount_minor BIGINT NOT NULL, person_id UUID, memo TEXT,
  PRIMARY KEY (txn_id, version, line),
  FOREIGN KEY (txn_id, version, household_id) REFERENCES txn_annotation (txn_id, version, household_id) ON DELETE CASCADE,
  FOREIGN KEY (person_id, household_id) REFERENCES person (id, household_id));

CREATE TABLE transfer_link (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  out_txn_id UUID NOT NULL UNIQUE, in_txn_id UUID NOT NULL UNIQUE,
  method TEXT NOT NULL, confidence NUMERIC(4,3) NOT NULL CHECK (confidence BETWEEN 0 AND 1),
  CHECK (out_txn_id <> in_txn_id),
  FOREIGN KEY (out_txn_id, household_id) REFERENCES txn (id, household_id),
  FOREIGN KEY (in_txn_id, household_id)  REFERENCES txn (id, household_id));

CREATE TABLE rule (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  priority INT NOT NULL, conditions JSONB NOT NULL, actions JSONB NOT NULL,
  origin TEXT NOT NULL CHECK (origin IN ('user','learned','agent_suggested')),
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('proposed','active','disabled')),
  hit_count INT NOT NULL DEFAULT 0, last_hit_at TIMESTAMPTZ);

-- Append-only (F9). as_of is the observation time; ingested_at when we stored it (F7).
CREATE TABLE balance_observation (
  account_id UUID NOT NULL, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  as_of TIMESTAMPTZ NOT NULL, current_minor BIGINT NOT NULL, available_minor BIGINT, limit_minor BIGINT,
  currency CHAR(3) NOT NULL REFERENCES currency, source data_source NOT NULL, source_ref TEXT,
  certainty certainty NOT NULL DEFAULT 'reported', ingested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (account_id, as_of, source),
  FOREIGN KEY (account_id, household_id) REFERENCES account (id, household_id) ON DELETE CASCADE);

-- ───────────── intelligence (Phase 1 subset)
CREATE TABLE financial_event (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  kind TEXT NOT NULL, due_on DATE, subject_kind TEXT, subject_id UUID, payload JSONB NOT NULL DEFAULT '{}',
  source_engine TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'upcoming', created_at TIMESTAMPTZ NOT NULL DEFAULT now());

CREATE TABLE insight (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  event_ids UUID[] NOT NULL DEFAULT '{}', detector TEXT NOT NULL, severity severity NOT NULL,
  value_estimate_minor BIGINT, value_currency CHAR(3) REFERENCES currency, confidence NUMERIC(4,3),
  title TEXT NOT NULL, body_md TEXT NOT NULL, facts JSONB NOT NULL,
  status TEXT NOT NULL DEFAULT 'new', dedupe_key TEXT NOT NULL, expires_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(), UNIQUE (household_id, dedupe_key),
  UNIQUE (id, household_id),
  CHECK ((value_estimate_minor IS NULL) = (value_currency IS NULL)));

CREATE TABLE notification (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  user_id UUID NOT NULL REFERENCES app_user, insight_id UUID, channel TEXT NOT NULL,
  scheduled_for TIMESTAMPTZ NOT NULL, sent_at TIMESTAMPTZ, opened_at TIMESTAMPTZ, suppressed_reason TEXT,
  FOREIGN KEY (insight_id, household_id) REFERENCES insight (id, household_id));

-- ───────────── email routes (ADR-022, F12). One person can have several routes.
-- connection_id is required for both kinds: a forwarding route's connection has adapter 'email'
-- and no credential_ref; an imap_pull route's connection holds the mailbox login in SecretStore.
CREATE TABLE email_route (
  id UUID PRIMARY KEY, household_id UUID NOT NULL REFERENCES household ON DELETE CASCADE,
  person_id UUID NOT NULL, consent_id UUID NOT NULL, connection_id UUID NOT NULL,
  kind email_route_kind NOT NULL,
  address_token_hash TEXT UNIQUE,          -- sha256 of a >=128-bit random token; the token is never stored
  folder TEXT,                             -- imap_pull: the one folder or label read
  allowed_senders TEXT[] NOT NULL DEFAULT '{}',
  verified_forwarder TEXT,                 -- the person's own address that forwards in
  status email_route_status NOT NULL DEFAULT 'pending_verification',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(), rotated_at TIMESTAMPTZ, revoked_at TIMESTAMPTZ,
  FOREIGN KEY (person_id, household_id)     REFERENCES person (id, household_id),
  FOREIGN KEY (consent_id, household_id)    REFERENCES consent (id, household_id),
  FOREIGN KEY (connection_id, household_id) REFERENCES connection (id, household_id) ON DELETE CASCADE,
  CHECK ((kind = 'forwarding') = (address_token_hash IS NOT NULL)),
  CHECK (kind <> 'imap_pull' OR folder IS NOT NULL),
  CHECK ((status = 'revoked') = (revoked_at IS NOT NULL)));
CREATE INDEX email_route_person ON email_route (household_id, person_id);

-- ───────────── platform: audit + outbox (household_id NULL = system rows)
CREATE TABLE audit_log (
  id BIGSERIAL PRIMARY KEY, household_id UUID, actor TEXT NOT NULL, action TEXT NOT NULL,
  target_kind TEXT, target_id TEXT, before_hash TEXT, after_hash TEXT, meta JSONB NOT NULL DEFAULT '{}',
  prev_hash TEXT, row_hash TEXT NOT NULL, at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE INDEX audit_log_chain ON audit_log (household_id, id);

CREATE TABLE outbox_event (
  id BIGSERIAL PRIMARY KEY, household_id UUID, aggregate TEXT NOT NULL, aggregate_id UUID, type TEXT NOT NULL,
  payload JSONB NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), processed_at TIMESTAMPTZ);
CREATE INDEX outbox_unprocessed ON outbox_event (id) WHERE processed_at IS NULL;

-- One row per (event, consumer). The consumer's own transaction writes delivered_at, so a
-- delivered pair is never handled twice; the dispatcher writes attempts/errors on failure.
CREATE TABLE outbox_delivery (
  event_id BIGINT NOT NULL REFERENCES outbox_event ON DELETE CASCADE, consumer TEXT NOT NULL,
  household_id UUID, delivered_at TIMESTAMPTZ, attempts INT NOT NULL DEFAULT 0,
  last_error TEXT, next_attempt_at TIMESTAMPTZ, dead_at TIMESTAMPTZ,
  PRIMARY KEY (event_id, consumer));

-- ───────────── triggers: category integrity (F1, F2)
CREATE FUNCTION category_parent_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE parent_hh uuid; found boolean;
BEGIN
  IF NEW.parent_id IS NULL THEN RETURN NEW; END IF;
  SELECT household_id, true INTO parent_hh, found FROM category WHERE id = NEW.parent_id;
  IF NOT coalesce(found, false) OR (parent_hh IS NOT NULL AND parent_hh IS DISTINCT FROM NEW.household_id) THEN
    RAISE EXCEPTION 'category parent must be a system category or one of the same household'
      USING ERRCODE = 'foreign_key_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER category_parent_check BEFORE INSERT OR UPDATE OF parent_id, household_id ON category
  FOR EACH ROW EXECUTE FUNCTION category_parent_check();

CREATE FUNCTION merchant_category_check() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.default_category_id IS NOT NULL AND NOT EXISTS (
       SELECT 1 FROM category WHERE id = NEW.default_category_id AND household_id IS NULL) THEN
    RAISE EXCEPTION 'merchant default category must be a system category'
      USING ERRCODE = 'foreign_key_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER merchant_category_check BEFORE INSERT OR UPDATE OF default_category_id ON merchant
  FOR EACH ROW EXECUTE FUNCTION merchant_category_check();

CREATE FUNCTION txn_split_category_check() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM category WHERE id = NEW.category_id
                 AND (household_id IS NULL OR household_id = NEW.household_id)) THEN
    RAISE EXCEPTION 'split category must be a system category or one of the same household'
      USING ERRCODE = 'foreign_key_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER txn_split_category_check BEFORE INSERT OR UPDATE OF category_id ON txn_split
  FOR EACH ROW EXECUTE FUNCTION txn_split_category_check();

-- ───────────── INV-01 (F8): the splits of an annotation version sum exactly to the txn amount.
-- Deferred to COMMIT so the lines of one split can be inserted one at a time.
CREATE FUNCTION txn_split_sums_to_amount() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE r record; total bigint; n int; amount bigint;
BEGIN
  IF TG_OP = 'DELETE' THEN r := OLD; ELSE r := NEW; END IF;
  SELECT count(*), coalesce(sum(amount_minor), 0) INTO n, total
    FROM txn_split WHERE txn_id = r.txn_id AND version = r.version;
  IF n = 0 THEN RETURN NULL; END IF;
  SELECT amount_minor INTO amount FROM txn WHERE id = r.txn_id;
  IF amount IS NOT NULL AND total <> amount THEN
    RAISE EXCEPTION 'INV-01: splits of txn % version % sum to %, txn amount is %', r.txn_id, r.version, total, amount
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER txn_split_sums_to_amount AFTER INSERT OR UPDATE OR DELETE ON txn_split
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION txn_split_sums_to_amount();

-- ───────────── audit hash chain (F10, spec §4.4)
-- One chain per household (NULL = system chain). audit_row_hash() is the single definition of
-- the hashed text, used by the insert trigger and by the verifier.
CREATE FUNCTION audit_row_hash(r audit_log) RETURNS text LANGUAGE sql IMMUTABLE AS $$
  SELECT encode(sha256(convert_to(jsonb_build_object(
    'id', r.id, 'household_id', r.household_id, 'actor', r.actor, 'action', r.action,
    'target_kind', r.target_kind, 'target_id', r.target_id,
    'before_hash', r.before_hash, 'after_hash', r.after_hash, 'meta', r.meta,
    'prev_hash', r.prev_hash,
    'at', to_char(r.at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'))::text, 'UTF8')), 'hex')
$$;

CREATE FUNCTION audit_log_chain() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  -- Under REPEATABLE READ the trigger could miss a row committed while it waited for the lock
  -- and fork the chain, so audit writes require READ COMMITTED.
  IF current_setting('transaction_isolation') <> 'read committed' THEN
    RAISE EXCEPTION 'audit_log writes need READ COMMITTED isolation';
  END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended('audit_log:' || coalesce(NEW.household_id::text, 'system'), 0));
  -- Ids are drawn after the lock, so id order is chain order within a household.
  NEW.id := nextval(pg_get_serial_sequence('audit_log', 'id'));
  NEW.at := now();
  SELECT row_hash INTO NEW.prev_hash FROM audit_log
    WHERE household_id IS NOT DISTINCT FROM NEW.household_id ORDER BY id DESC LIMIT 1;
  NEW.row_hash := audit_row_hash(NEW);
  RETURN NEW;
END $$;
CREATE TRIGGER audit_log_chain BEFORE INSERT ON audit_log FOR EACH ROW EXECUTE FUNCTION audit_log_chain();

CREATE FUNCTION audit_log_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'audit_log is append-only' USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER audit_log_guard BEFORE UPDATE OR DELETE ON audit_log FOR EACH ROW EXECUTE FUNCTION audit_log_guard();
CREATE TRIGGER audit_log_guard_truncate BEFORE TRUNCATE ON audit_log FOR EACH STATEMENT EXECUTE FUNCTION audit_log_guard();

-- ───────────── outbox wake-up
CREATE FUNCTION outbox_notify() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN PERFORM pg_notify('outbox_event', ''); RETURN NULL; END $$;
CREATE TRIGGER outbox_notify AFTER INSERT ON outbox_event FOR EACH STATEMENT EXECUTE FUNCTION outbox_notify();

-- ───────────── row-level security
-- Plain household tables: one policy, enabled and FORCED so the owner role is bound too.
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY[
    'person','consent','connection','sync_run','raw_record','account','account_ownership',
    'provider_account_link','txn','txn_annotation','txn_split','transfer_link','rule',
    'balance_observation','financial_event','insight','notification','email_route'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format($p$CREATE POLICY hh_isolation ON %I
                     USING (household_id = app_household())
                     WITH CHECK (household_id = app_household())$p$, t);
  END LOOP;
END $$;

-- Tables with system rows (household_id NULL): visible and writable only in system scope.
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['audit_log','outbox_event','outbox_delivery'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format($p$CREATE POLICY hh_isolation ON %I
                     USING (household_id IS NOT DISTINCT FROM app_household())
                     WITH CHECK (household_id IS NOT DISTINCT FROM app_household())$p$, t);
  END LOOP;
END $$;
-- The dispatcher works across households, by an explicit policy instead of BYPASSRLS.
CREATE POLICY dispatcher_all ON outbox_event    TO dg_dispatcher USING (true) WITH CHECK (true);
CREATE POLICY dispatcher_all ON outbox_delivery TO dg_dispatcher USING (true) WITH CHECK (true);

-- F1: system categories are readable by everyone; only the owner (seed) writes them.
ALTER TABLE category ENABLE ROW LEVEL SECURITY;
ALTER TABLE category FORCE ROW LEVEL SECURITY;
CREATE POLICY category_read  ON category FOR SELECT USING (household_id IS NULL OR household_id = app_household());
CREATE POLICY category_write ON category FOR INSERT WITH CHECK (household_id = app_household());
CREATE POLICY category_update ON category FOR UPDATE USING (household_id = app_household()) WITH CHECK (household_id = app_household());
CREATE POLICY category_delete ON category FOR DELETE USING (household_id = app_household());
CREATE POLICY category_system ON category TO dg_owner USING (household_id IS NULL) WITH CHECK (household_id IS NULL);

-- F3: a household is visible when it is the current one or the current user is a member.
ALTER TABLE household ENABLE ROW LEVEL SECURITY;
ALTER TABLE household FORCE ROW LEVEL SECURITY;
CREATE POLICY household_access ON household
  USING (id = app_household()
         OR EXISTS (SELECT 1 FROM membership m WHERE m.household_id = household.id AND m.user_id = app_user_id()))
  WITH CHECK (id = app_household());

-- F4: membership by user (sign-in: "which households am I in?") or by household.
ALTER TABLE membership ENABLE ROW LEVEL SECURITY;
ALTER TABLE membership FORCE ROW LEVEL SECURITY;
CREATE POLICY membership_access ON membership
  USING (user_id = app_user_id() OR household_id = app_household())
  WITH CHECK (household_id = app_household());

-- F4: a user row is visible to that user and to members of a household they share.
ALTER TABLE app_user ENABLE ROW LEVEL SECURITY;
ALTER TABLE app_user FORCE ROW LEVEL SECURITY;
CREATE POLICY app_user_access ON app_user
  USING (id = app_user_id()
         OR EXISTS (SELECT 1 FROM membership m WHERE m.user_id = app_user.id AND m.household_id = app_household()))
  WITH CHECK (id = app_user_id());

-- ───────────── grants (F9). Nothing for PUBLIC; the owner keeps DDL.
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO dg_app, dg_dispatcher;

GRANT SELECT ON currency, fx_rate, rule_set_version, institution, merchant TO dg_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON
  app_user, household, person, membership, consent, connection, sync_run, account, account_ownership,
  provider_account_link, category, txn, transfer_link, rule, financial_event, insight, notification,
  email_route TO dg_app;
-- Append-only facts: insert and read, never change.
GRANT SELECT, INSERT ON raw_record, txn_annotation, txn_split, balance_observation, audit_log TO dg_app;
GRANT SELECT, INSERT ON outbox_event TO dg_app;
GRANT SELECT, INSERT, UPDATE (delivered_at) ON outbox_delivery TO dg_app;
GRANT USAGE ON SEQUENCE audit_log_id_seq, outbox_event_id_seq TO dg_app;

GRANT SELECT, UPDATE (processed_at) ON outbox_event TO dg_dispatcher;
GRANT SELECT, INSERT, UPDATE ON outbox_delivery TO dg_dispatcher;
