-- 0002_identity: sign-in, sessions, devices, passkeys and the household rules of M0.4
-- (docs/specs/M0.4.md §4.3, §4.4). Run as dg_owner. The dg_auth role itself is created by
-- infra/postgres/roles.sql, like the other roles; this migration only grants.

-- ───────────── types
CREATE TYPE auth_challenge_purpose AS ENUM
  ('apple_sign_in', 'apple_web_sign_in', 'webauthn_register', 'webauthn_login');
-- production / development: an App Attest key and Apple's environment for it.
-- software: a plain P-256 key, accepted only when the server runs with DG_ENV=dev (simulator).
CREATE TYPE device_key_kind AS ENUM ('production', 'development', 'software');
CREATE TYPE auth_session_kind AS ENUM ('app', 'console');

-- ───────────── changes to M0.3 identity tables
ALTER TABLE app_user
  ADD COLUMN display_name TEXT CHECK (display_name IS NULL OR length(display_name) BETWEEN 1 AND 200),
  ADD COLUMN disabled_at TIMESTAMPTZ;

-- docs/01 §3 Consent kinds. One active consent per person and kind; revocation is a new fact
-- (revoked_at), never a delete or an edit of what was granted.
ALTER TABLE consent
  ADD CONSTRAINT consent_kind_known
  CHECK (kind IN ('account_access', 'ai_access', 'ai_memory', 'email_ingest', 'advisor_share'));
CREATE UNIQUE INDEX consent_one_active ON consent (household_id, person_id, kind)
  NULLS NOT DISTINCT WHERE revoked_at IS NULL;

CREATE FUNCTION consent_revoke_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.revoked_at IS NOT NULL THEN
    RAISE EXCEPTION 'consent % is already revoked', OLD.id USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.revoked_at IS NULL
     OR (NEW.id, NEW.household_id, NEW.person_id, NEW.kind, NEW.scope, NEW.granted_at)
        IS DISTINCT FROM (OLD.id, OLD.household_id, OLD.person_id, OLD.kind, OLD.scope, OLD.granted_at)
  THEN
    RAISE EXCEPTION 'a consent can only be revoked (set revoked_at), never edited'
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER consent_revoke_only BEFORE UPDATE ON consent
  FOR EACH ROW EXECUTE FUNCTION consent_revoke_only();

-- A login is at most one Person per household.
ALTER TABLE person ADD CONSTRAINT person_one_per_user UNIQUE (household_id, user_id);
ALTER TABLE person ADD CONSTRAINT person_birth_date_plausible
  CHECK (birth_date IS NULL OR birth_date >= DATE '1900-01-01');

-- docs/01 §3: a household keeps at least one owner. Checked at COMMIT, so an ownership hand-over
-- inside one transaction works. The check must see every membership of the household, whatever
-- scope the caller is in, so it runs as the table owner with read-only policies for that role.
CREATE POLICY membership_invariant_read ON membership FOR SELECT TO dg_owner USING (true);
CREATE POLICY household_invariant_read ON household FOR SELECT TO dg_owner USING (true);
CREATE FUNCTION membership_keeps_an_owner() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
  -- A household that no longer exists is being deleted (cascade): nothing to keep.
  IF EXISTS (SELECT 1 FROM household WHERE id = OLD.household_id)
     AND NOT EXISTS (SELECT 1 FROM membership
                     WHERE household_id = OLD.household_id AND role = 'owner') THEN
    RAISE EXCEPTION 'household % must keep at least one owner', OLD.household_id
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION membership_keeps_an_owner() FROM PUBLIC;
CREATE CONSTRAINT TRIGGER membership_keeps_an_owner
  AFTER UPDATE OR DELETE ON membership DEFERRABLE INITIALLY DEFERRED
  FOR EACH ROW EXECUTE FUNCTION membership_keeps_an_owner();

-- ───────────── auth tables (keyed by login, not household: docs/specs/M0.4.md §4.4)
-- Single-use challenges: Apple nonces and WebAuthn challenges. Only the hash is stored.
CREATE TABLE auth_challenge (
  id UUID PRIMARY KEY,
  purpose auth_challenge_purpose NOT NULL,
  challenge_hash BYTEA NOT NULL UNIQUE CHECK (length(challenge_hash) = 32),
  binding_hash BYTEA CHECK (binding_hash IS NULL OR length(binding_hash) = 32),  -- web SIWA state
  user_id UUID REFERENCES app_user ON DELETE CASCADE,       -- webauthn_register: who enrols
  created_at TIMESTAMPTZ NOT NULL,
  expires_at TIMESTAMPTZ NOT NULL,
  consumed_at TIMESTAMPTZ,
  CHECK (expires_at > created_at));
CREATE INDEX auth_challenge_expiry ON auth_challenge (expires_at);

CREATE TABLE auth_device (
  id UUID PRIMARY KEY,
  user_id UUID NOT NULL REFERENCES app_user ON DELETE CASCADE,
  key_id BYTEA NOT NULL UNIQUE,                 -- App Attest key id (sha256 of the public key)
  public_key BYTEA NOT NULL,                    -- SubjectPublicKeyInfo, DER
  key_kind device_key_kind NOT NULL,
  sign_count BIGINT NOT NULL DEFAULT 0 CHECK (sign_count >= 0),
  name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
  platform TEXT NOT NULL CHECK (length(platform) BETWEEN 1 AND 50),
  created_at TIMESTAMPTZ NOT NULL,
  last_seen_at TIMESTAMPTZ NOT NULL,
  revoked_at TIMESTAMPTZ,
  revoke_reason TEXT,
  UNIQUE (id, user_id),
  CHECK ((revoked_at IS NULL) = (revoke_reason IS NULL)));
CREATE INDEX auth_device_user ON auth_device (user_id);

-- One row per issued token pair. Rotation marks the row rotated and adds a row in the same
-- family; presenting a rotated refresh token is the reuse signal.
CREATE TABLE auth_session (
  id UUID PRIMARY KEY,
  user_id UUID NOT NULL REFERENCES app_user ON DELETE CASCADE,
  kind auth_session_kind NOT NULL,
  device_id UUID,
  household_id UUID,
  family_id UUID NOT NULL,
  parent_id UUID REFERENCES auth_session ON DELETE SET NULL,  -- the session this one rotated from
  access_hash BYTEA NOT NULL UNIQUE CHECK (length(access_hash) = 32),
  access_expires_at TIMESTAMPTZ NOT NULL,
  refresh_hash BYTEA UNIQUE CHECK (refresh_hash IS NULL OR length(refresh_hash) = 32),
  refresh_expires_at TIMESTAMPTZ,
  absolute_expires_at TIMESTAMPTZ NOT NULL,
  step_up_at TIMESTAMPTZ,                       -- console: last fresh sign-in (passkey enrolment)
  created_at TIMESTAMPTZ NOT NULL,
  last_seen_at TIMESTAMPTZ NOT NULL,
  rotated_at TIMESTAMPTZ,
  revoked_at TIMESTAMPTZ,
  revoke_reason TEXT,
  FOREIGN KEY (device_id, user_id) REFERENCES auth_device (id, user_id) ON DELETE CASCADE,
  -- A session can only act in a household its user belongs to; leaving unbinds it.
  FOREIGN KEY (user_id, household_id) REFERENCES membership (user_id, household_id)
    ON DELETE SET NULL (household_id),
  CHECK ((kind = 'app') = (device_id IS NOT NULL)),
  CHECK ((kind = 'app') = (refresh_hash IS NOT NULL)),
  CHECK ((refresh_hash IS NULL) = (refresh_expires_at IS NULL)),
  CHECK ((revoked_at IS NULL) = (revoke_reason IS NULL)));
CREATE INDEX auth_session_user ON auth_session (user_id);
CREATE INDEX auth_session_family ON auth_session (family_id);
CREATE INDEX auth_session_device ON auth_session (device_id);
CREATE INDEX auth_session_parent ON auth_session (parent_id);

-- Idempotency-Key replay for household writes (docs/02 §5). Keyed by login, because creating a
-- household happens before there is one. Auth routes never store responses: they hold tokens.
CREATE TABLE idempotency_key (
  user_id UUID NOT NULL REFERENCES app_user ON DELETE CASCADE,
  key TEXT NOT NULL CHECK (length(key) BETWEEN 8 AND 200),
  request_hash BYTEA NOT NULL CHECK (length(request_hash) = 32),
  status_code SMALLINT NOT NULL,
  response JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL,
  expires_at TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (user_id, key));
CREATE INDEX idempotency_key_expiry ON idempotency_key (expires_at);

CREATE TABLE webauthn_credential (
  id UUID PRIMARY KEY,
  user_id UUID NOT NULL REFERENCES app_user ON DELETE CASCADE,
  credential_id BYTEA NOT NULL UNIQUE,
  public_key BYTEA NOT NULL,                    -- COSE key
  sign_count BIGINT NOT NULL DEFAULT 0 CHECK (sign_count >= 0),
  transports TEXT[] NOT NULL DEFAULT '{}',
  aaguid UUID,
  backed_up BOOLEAN NOT NULL DEFAULT false,
  name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
  created_at TIMESTAMPTZ NOT NULL,
  last_used_at TIMESTAMPTZ,
  revoked_at TIMESTAMPTZ,
  revoke_reason TEXT,
  CHECK ((revoked_at IS NULL) = (revoke_reason IS NULL)));
CREATE INDEX webauthn_credential_user ON webauthn_credential (user_id);

-- ───────────── row-level security
-- The app role sees a login's own sessions, devices and passkeys (user scope).
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['auth_device', 'auth_session', 'webauthn_credential', 'idempotency_key'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format($p$CREATE POLICY user_isolation ON %I TO dg_app
                     USING (user_id = app_user_id()) WITH CHECK (user_id = app_user_id())$p$, t);
  END LOOP;
END $$;

-- dg_auth resolves tokens, challenges and passkeys before a user is known (§4.3). Its policies
-- are open, but its grants are narrow and column-limited, and it reaches no financial table.
ALTER TABLE auth_challenge ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth_challenge FORCE ROW LEVEL SECURITY;
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['auth_challenge', 'auth_device', 'auth_session', 'webauthn_credential',
                           'idempotency_key', 'app_user', 'membership'] LOOP
    EXECUTE format('CREATE POLICY auth_lookup ON %I TO dg_auth USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;

-- ───────────── grants
REVOKE DELETE ON app_user, consent FROM dg_app;

GRANT SELECT, INSERT ON auth_device TO dg_app;
GRANT UPDATE (name, sign_count, last_seen_at, revoked_at, revoke_reason) ON auth_device TO dg_app;
GRANT SELECT, INSERT ON auth_session TO dg_app;
GRANT UPDATE (household_id, last_seen_at, rotated_at, revoked_at, revoke_reason)
  ON auth_session TO dg_app;
GRANT SELECT, INSERT ON webauthn_credential TO dg_app;
GRANT SELECT, INSERT, DELETE ON idempotency_key TO dg_app;
GRANT UPDATE (name, sign_count, last_used_at, revoked_at, revoke_reason)
  ON webauthn_credential TO dg_app;

GRANT USAGE ON SCHEMA public TO dg_auth;
GRANT SELECT, INSERT, DELETE ON auth_challenge TO dg_auth;
GRANT UPDATE (consumed_at) ON auth_challenge TO dg_auth;
GRANT SELECT (id, apple_sub, disabled_at) ON app_user TO dg_auth;
GRANT SELECT (user_id, household_id, role) ON membership TO dg_auth;
GRANT SELECT ON auth_session TO dg_auth;
GRANT SELECT (expires_at), DELETE ON idempotency_key TO dg_auth;  -- purge of expired keys
GRANT UPDATE (last_seen_at) ON auth_session TO dg_auth;
GRANT SELECT (id, user_id, key_id, public_key, key_kind, sign_count, revoked_at)
  ON auth_device TO dg_auth;
GRANT SELECT (id, user_id, credential_id, public_key, sign_count, revoked_at)
  ON webauthn_credential TO dg_auth;
