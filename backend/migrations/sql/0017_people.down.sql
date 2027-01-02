-- Reverses 0017_people.up.sql. The version before it knows nobody who left, and the one before
-- that hides nothing, so this refuses while someone's sealed accounts are kept.
ALTER TABLE account NO FORCE ROW LEVEL SECURITY;
ALTER TABLE account_ownership NO FORCE ROW LEVEL SECURITY;
ALTER TABLE person NO FORCE ROW LEVEL SECURITY;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM account a WHERE a.visibility <> 'shared' AND account_sealed(a.id)) THEN
    RAISE EXCEPTION '0017_people cannot be undone while accounts of someone who left are sealed';
  END IF;
END $$;
ALTER TABLE account FORCE ROW LEVEL SECURITY;
ALTER TABLE account_ownership FORCE ROW LEVEL SECURITY;
ALTER TABLE person FORCE ROW LEVEL SECURITY;

DROP FUNCTION app_household_empty();
DROP FUNCTION app_end_membership(uuid, timestamptz);
DROP TRIGGER person_login_changed ON person;
CREATE TRIGGER person_login_changed AFTER UPDATE OF user_id ON person
  FOR EACH ROW WHEN (OLD.user_id IS DISTINCT FROM NEW.user_id)
  EXECUTE FUNCTION person_login_changed();
CREATE OR REPLACE FUNCTION app_hidden_accounts() RETURNS uuid[]
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT CASE WHEN app_full_view() THEN '{}'::uuid[]
    ELSE accounts_closed_to(app_person(), '{private}') END
$$;
CREATE OR REPLACE FUNCTION account_level(p_account uuid) RETURNS visibility
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT COALESCE(max(o.visibility), 'shared')
  FROM account_ownership o JOIN person p ON p.id = o.person_id
  WHERE o.account_id = p_account AND p.user_id IS NOT NULL
$$;
DROP FUNCTION account_sealed(uuid);
DROP TABLE household_invitation;
DROP TRIGGER person_keeps_login ON person;
DROP FUNCTION person_keeps_login();
ALTER TABLE person DROP COLUMN left_at;
