-- Reverses 0002_identity.up.sql. Destroys sessions, devices and passkeys (everyone signs in again).
REVOKE ALL ON auth_challenge, auth_device, auth_session, webauthn_credential, idempotency_key
  FROM dg_app, dg_auth;
REVOKE ALL ON app_user, membership FROM dg_auth;
REVOKE USAGE ON SCHEMA public FROM dg_auth;
GRANT DELETE ON app_user, consent TO dg_app;

DROP POLICY IF EXISTS auth_lookup ON app_user;
DROP POLICY IF EXISTS auth_lookup ON membership;
DROP TABLE IF EXISTS idempotency_key, webauthn_credential, auth_session, auth_device, auth_challenge;

DROP TRIGGER IF EXISTS membership_keeps_an_owner ON membership;
DROP FUNCTION IF EXISTS membership_keeps_an_owner();
DROP POLICY IF EXISTS membership_invariant_read ON membership;
DROP POLICY IF EXISTS household_invariant_read ON household;

ALTER TABLE person DROP CONSTRAINT IF EXISTS person_birth_date_plausible;
ALTER TABLE person DROP CONSTRAINT IF EXISTS person_one_per_user;

DROP TRIGGER IF EXISTS consent_revoke_only ON consent;
DROP FUNCTION IF EXISTS consent_revoke_only();
DROP INDEX IF EXISTS consent_one_active;
ALTER TABLE consent DROP CONSTRAINT IF EXISTS consent_kind_known;

ALTER TABLE app_user DROP COLUMN IF EXISTS disabled_at, DROP COLUMN IF EXISTS display_name;

DROP TYPE IF EXISTS auth_session_kind, device_key_kind, auth_challenge_purpose;
