-- 0017_people (docs/specs/M1.12.md §4, §7): joining, leaving and the accounts of who left.
--
-- Someone who leaves loses the membership at once but stays on record as a person, still tied to
-- their login. Their own accounts that weren't Shared are then sealed: nobody sees them until the
-- same login is a member again. No new database role.

ALTER TABLE person ADD COLUMN left_at TIMESTAMPTZ,
  ADD CONSTRAINT person_left_had_a_login CHECK (left_at IS NULL OR user_id IS NOT NULL);

-- A person's place belongs to one login for good: whoever gets it sees their private accounts.
CREATE FUNCTION person_keeps_login() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'a person''s sign-in cannot be given to someone else'
    USING ERRCODE = 'check_violation', CONSTRAINT = 'person_keeps_login';
END $$;
CREATE TRIGGER person_keeps_login BEFORE UPDATE OF user_id ON person
  FOR EACH ROW WHEN (OLD.user_id IS NOT NULL AND OLD.user_id IS DISTINCT FROM NEW.user_id)
  EXECUTE FUNCTION person_keeps_login();

-- ───────────── invitations
CREATE TABLE household_invitation (
  id UUID PRIMARY KEY,
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  role member_role NOT NULL CHECK (role IN ('owner', 'adult', 'viewer')),
  person_id UUID,                      -- someone already listed; else a new person is made
  display_name TEXT NOT NULL CHECK (length(display_name) BETWEEN 1 AND 200),
  relationship TEXT NOT NULL CHECK (relationship IN ('partner', 'child', 'other')),
  household_name TEXT NOT NULL,        -- as shown to who joins, who can't read the household yet
  invited_by UUID NOT NULL REFERENCES app_user(id),
  invited_by_name TEXT NOT NULL,
  code_hash BYTEA NOT NULL UNIQUE CHECK (length(code_hash) = 32),  -- never the code itself
  created_at TIMESTAMPTZ NOT NULL,
  expires_at TIMESTAMPTZ NOT NULL,
  claimed_by UUID REFERENCES app_user(id),
  claimed_at TIMESTAMPTZ,
  match_number TEXT CHECK (match_number ~ '^[0-9]{6}$'),
  closed_at TIMESTAMPTZ,
  outcome TEXT CHECK (outcome IN ('confirmed', 'declined', 'cancelled')),
  closed_by UUID REFERENCES app_user(id),
  UNIQUE (id, household_id),
  FOREIGN KEY (person_id, household_id) REFERENCES person(id, household_id) ON DELETE CASCADE,
  CHECK (expires_at > created_at),
  CHECK ((claimed_by IS NULL) = (claimed_at IS NULL) AND (claimed_by IS NULL) = (match_number IS NULL)),
  CHECK ((closed_at IS NULL) = (outcome IS NULL)),
  CHECK (outcome IS DISTINCT FROM 'confirmed' OR claimed_by IS NOT NULL));
CREATE INDEX household_invitation_household ON household_invitation (household_id, created_at DESC);
CREATE INDEX household_invitation_claimed ON household_invitation (claimed_by)
  WHERE claimed_by IS NOT NULL;

ALTER TABLE household_invitation ENABLE ROW LEVEL SECURITY;
ALTER TABLE household_invitation FORCE ROW LEVEL SECURITY;
CREATE POLICY hh_isolation ON household_invitation
  USING (household_id = app_household()) WITH CHECK (household_id = app_household());
-- Who entered the code follows their own request before they belong to the household.
CREATE POLICY claimant_read ON household_invitation FOR SELECT TO dg_app
  USING (claimed_by = app_user_id());
GRANT SELECT, INSERT, UPDATE ON household_invitation TO dg_app;
-- A code is looked up like a token (M0.4 §4.3): before the household is known.
CREATE POLICY auth_lookup ON household_invitation FOR SELECT TO dg_auth USING (true);
GRANT SELECT (id, household_id, code_hash, expires_at, claimed_by, closed_at)
  ON household_invitation TO dg_auth;

-- ───────────── who counts as an owner once someone left
CREATE FUNCTION account_sealed(p_account uuid) RETURNS boolean
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT COALESCE(bool_and(p.left_at IS NOT NULL), false)
  FROM account_ownership o JOIN person p ON p.id = o.person_id
  WHERE o.account_id = p_account AND p.user_id IS NOT NULL
$$;
-- The choices of owners who are still here; of those who left only when nobody else owns it.
CREATE OR REPLACE FUNCTION account_level(p_account uuid) RETURNS visibility
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT COALESCE(max(o.visibility) FILTER (WHERE p.left_at IS NULL), max(o.visibility), 'shared')
  FROM account_ownership o JOIN person p ON p.id = o.person_id
  WHERE o.account_id = p_account AND p.user_id IS NOT NULL
$$;
-- A balance-only account whose owners all left shows no balance either.
CREATE OR REPLACE FUNCTION app_hidden_accounts() RETURNS uuid[]
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT CASE WHEN app_full_view() THEN '{}'::uuid[]
    ELSE accounts_closed_to(app_person(), '{private}') || ARRAY(
      SELECT a.id FROM account a WHERE a.household_id = app_household()
        AND a.visibility = 'balance_only' AND account_sealed(a.id)
        AND NOT EXISTS (SELECT 1 FROM account_ownership o
                        WHERE o.account_id = a.id AND o.person_id = app_person())) END
$$;
DROP TRIGGER person_login_changed ON person;
CREATE TRIGGER person_login_changed AFTER UPDATE OF user_id, left_at ON person
  FOR EACH ROW WHEN (OLD.user_id IS DISTINCT FROM NEW.user_id
                     OR OLD.left_at IS DISTINCT FROM NEW.left_at)
  EXECUTE FUNCTION person_login_changed();

-- ───────────── leaving
-- One step, because it touches rows the caller may not read: the person's own consents and
-- accounts. Returns the consents it withdrew. Only an owner, or the person, may ask.
CREATE FUNCTION app_end_membership(p_user uuid, p_at timestamptz)
  RETURNS TABLE (consent_id uuid, kind text, person_id uuid)
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
#variable_conflict use_column
DECLARE gone uuid;
BEGIN
  IF p_user IS DISTINCT FROM app_user_id() AND NOT EXISTS (SELECT 1 FROM membership m
      WHERE m.household_id = app_household() AND m.user_id = app_user_id() AND m.role = 'owner') THEN
    RAISE EXCEPTION 'only an owner may remove someone' USING ERRCODE = 'insufficient_privilege';
  END IF;
  SELECT p.id INTO gone FROM person p WHERE p.household_id = app_household() AND p.user_id = p_user;
  -- Joint accounts keep the level in force as the choice of whoever stays.
  UPDATE account_ownership o SET visibility = a.visibility
  FROM account a, person p
  WHERE a.id = o.account_id AND a.household_id = app_household() AND o.person_id <> gone
    AND p.id = o.person_id AND p.user_id IS NOT NULL AND p.left_at IS NULL
    AND o.visibility <> a.visibility
    AND EXISTS (SELECT 1 FROM account_ownership g WHERE g.account_id = a.id AND g.person_id = gone);
  UPDATE person SET left_at = p_at WHERE id = gone;
  UPDATE household_invitation i SET closed_at = p_at, outcome = 'cancelled', closed_by = app_user_id()
  WHERE i.household_id = app_household() AND i.invited_by = p_user AND i.closed_at IS NULL;
  DELETE FROM link_session l WHERE l.household_id = app_household() AND l.user_id = p_user;
  DELETE FROM membership m WHERE m.household_id = app_household() AND m.user_id = p_user;
  RETURN QUERY UPDATE consent c SET revoked_at = p_at
    WHERE c.household_id = app_household() AND c.person_id = gone AND c.revoked_at IS NULL
    RETURNING c.id, c.kind::text, c.person_id;
END $$;

-- Nothing in it that anyone could miss, hidden accounts included; only one member.
CREATE FUNCTION app_household_empty() RETURNS boolean
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT NOT EXISTS (SELECT 1 FROM account WHERE household_id = app_household())
    AND NOT EXISTS (SELECT 1 FROM connection WHERE household_id = app_household())
    AND NOT EXISTS (SELECT 1 FROM document WHERE household_id = app_household())
    AND NOT EXISTS (SELECT 1 FROM import_batch WHERE household_id = app_household())
    AND (SELECT count(*) FROM membership WHERE household_id = app_household()) <= 1
$$;

REVOKE ALL ON FUNCTION person_keeps_login(), account_sealed(uuid),
  app_end_membership(uuid, timestamptz), app_household_empty() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_end_membership(uuid, timestamptz), app_household_empty() TO dg_app;
