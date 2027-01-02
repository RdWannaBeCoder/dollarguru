-- 0016_sharing (docs/specs/M1.12.md §3, §7): who in the household sees an account.
--
-- Each owner picks a level; the strictest of those who can sign in applies and is kept on
-- account.visibility. Restrictive policies for dg_app then hide an account, or only its
-- activity, from everyone who does not own it. They fail closed: a session that names no person
-- sees no private row. Background jobs say so explicitly with app.full_view
-- (db.session.job_scope; an architecture test keeps it out of the API). No new database role.

-- ───────────── levels, from open to strict: max() is the strictest
ALTER TYPE visibility RENAME TO visibility_before_0016;
CREATE TYPE visibility AS ENUM ('shared', 'balance_only', 'private');
ALTER TABLE account
  ALTER COLUMN visibility DROP DEFAULT,
  ALTER COLUMN visibility TYPE visibility USING visibility::text::visibility,
  ALTER COLUMN visibility SET DEFAULT 'shared';
DROP TYPE visibility_before_0016;

ALTER TABLE account_ownership ADD COLUMN visibility visibility NOT NULL DEFAULT 'shared';
-- Bumped when someone may see other accounts than before: phones then reload (/v1/sync, §3.3).
ALTER TABLE household ADD COLUMN sharing_epoch BIGINT NOT NULL DEFAULT 0;
-- A rule learned from corrections in accounts others can't see belongs to one person (§3.3).
ALTER TABLE rule ADD COLUMN person_id UUID,
  ADD FOREIGN KEY (person_id, household_id) REFERENCES person(id, household_id) ON DELETE CASCADE;

-- Until now the level was stored and never enforced. It becomes the choice of the owners who
-- can sign in; an account nobody could open again becomes Shared.
ALTER TABLE account NO FORCE ROW LEVEL SECURITY;
ALTER TABLE account_ownership NO FORCE ROW LEVEL SECURITY;
ALTER TABLE person NO FORCE ROW LEVEL SECURITY;
DO $$
DECLARE opened bigint;
BEGIN
  UPDATE account_ownership o SET visibility = a.visibility
  FROM account a, person p
  WHERE a.id = o.account_id AND a.visibility <> 'shared'
    AND p.id = o.person_id AND p.user_id IS NOT NULL;
  UPDATE account a SET visibility = 'shared'
  WHERE a.visibility <> 'shared' AND NOT EXISTS (
    SELECT 1 FROM account_ownership o JOIN person p ON p.id = o.person_id
    WHERE o.account_id = a.id AND p.user_id IS NOT NULL);
  GET DIAGNOSTICS opened = ROW_COUNT;
  RAISE NOTICE '0016_sharing: % private accounts had no owner who can sign in; now shared', opened;
END $$;
-- The import route of someone's own files is theirs (until now it named nobody).
ALTER TABLE connection NO FORCE ROW LEVEL SECURITY;
ALTER TABLE import_batch NO FORCE ROW LEVEL SECURITY;
UPDATE connection c SET person_id = p.id
FROM person p
WHERE c.adapter = 'file' AND c.person_id IS NULL AND p.household_id = c.household_id
  AND p.user_id IS NOT NULL
  AND EXISTS (SELECT 1 FROM import_batch b WHERE b.connection_id = c.id)
  AND NOT EXISTS (SELECT 1 FROM import_batch b WHERE b.connection_id = c.id
                  AND b.created_by <> 'user:' || p.user_id::text)
  AND NOT EXISTS (SELECT 1 FROM connection o WHERE o.adapter = 'file' AND o.person_id = p.id
                  AND o.institution_id IS NOT DISTINCT FROM c.institution_id
                  AND o.household_id = c.household_id);
ALTER TABLE connection FORCE ROW LEVEL SECURITY;
ALTER TABLE import_batch FORCE ROW LEVEL SECURITY;
ALTER TABLE account FORCE ROW LEVEL SECURITY;
ALTER TABLE account_ownership FORCE ROW LEVEL SECURITY;
ALTER TABLE person FORCE ROW LEVEL SECURITY;

-- ───────────── keeping account.visibility true
-- These run as the table owner, still inside the caller's household (hh_isolation applies).
CREATE FUNCTION account_level(p_account uuid) RETURNS visibility
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT COALESCE(max(o.visibility), 'shared')
  FROM account_ownership o JOIN person p ON p.id = o.person_id
  WHERE o.account_id = p_account AND p.user_id IS NOT NULL
$$;

-- Nobody sets the level on the account itself: whatever is written becomes what its owners chose.
CREATE FUNCTION account_level_derived() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
  IF NEW.household_id IS DISTINCT FROM app_household() THEN
    RAISE EXCEPTION 'an account''s level can only be set inside its household'
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  NEW.visibility := account_level(NEW.id);
  RETURN NEW;
END $$;
CREATE TRIGGER account_level_derived BEFORE INSERT OR UPDATE OF visibility ON account
  FOR EACH ROW EXECUTE FUNCTION account_level_derived();

-- Apply a change of owners or levels. An account made in this same transaction was never on a
-- phone, so it needs no reload.
CREATE FUNCTION account_sharing_changed(p_account uuid) RETURNS void
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
  UPDATE account SET visibility = account_level(id)
  WHERE id = p_account AND visibility <> account_level(id);
  UPDATE household SET sharing_epoch = sharing_epoch + 1
  WHERE id = (SELECT household_id FROM account WHERE id = p_account AND created_at < now());
END $$;

CREATE FUNCTION ownership_changed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
  IF TG_OP <> 'INSERT' THEN PERFORM account_sharing_changed(OLD.account_id); END IF;
  IF TG_OP = 'INSERT' OR (TG_OP = 'UPDATE' AND NEW.account_id <> OLD.account_id) THEN
    PERFORM account_sharing_changed(NEW.account_id);
  END IF;
  RETURN NULL;
END $$;
CREATE TRIGGER ownership_changed AFTER INSERT OR DELETE OR UPDATE ON account_ownership
  FOR EACH ROW EXECUTE FUNCTION ownership_changed();

CREATE FUNCTION person_login_changed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
  PERFORM account_sharing_changed(o.account_id) FROM account_ownership o
  WHERE o.person_id = NEW.id;
  RETURN NULL;
END $$;
CREATE TRIGGER person_login_changed AFTER UPDATE OF user_id ON person
  FOR EACH ROW WHEN (OLD.user_id IS DISTINCT FROM NEW.user_id)
  EXECUTE FUNCTION person_login_changed();

CREATE FUNCTION app_full_view() RETURNS boolean LANGUAGE sql STABLE AS $$
  SELECT COALESCE(current_setting('app.full_view', true), '') = 'on'
$$;

-- Agreeing to read one file, one bank or one mailbox says that there is one.
CREATE FUNCTION consent_is_personal(p_kind text) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
  SELECT p_kind IN ('llm_document_extraction', 'account_access', 'email_ingest')
$$;
-- Theirs alone to know; someone without a login has nobody else to look after it.
CREATE FUNCTION app_theirs_alone(p_person uuid) RETURNS boolean
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT NOT app_full_view() AND EXISTS (SELECT 1 FROM person WHERE id = p_person
    AND user_id IS NOT NULL AND user_id IS DISTINCT FROM app_user_id())
$$;

-- ───────────── what the signed-in person may not see

CREATE FUNCTION app_person() RETURNS uuid
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT id FROM person WHERE household_id = app_household() AND user_id = app_user_id()
$$;

-- Accounts at one of these levels that `p_person` does not own. NULL owns nothing.
CREATE FUNCTION accounts_closed_to(p_person uuid, p_levels visibility[]) RETURNS uuid[]
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT COALESCE(array_agg(a.id), '{}') FROM account a
  WHERE a.household_id = app_household() AND a.visibility = ANY (p_levels)
    AND NOT EXISTS (SELECT 1 FROM account_ownership o
                    WHERE o.account_id = a.id AND o.person_id = p_person)
$$;

-- Accounts that don't exist as far as this person can tell.
CREATE FUNCTION app_hidden_accounts() RETURNS uuid[]
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT CASE WHEN app_full_view() THEN '{}'::uuid[]
    ELSE accounts_closed_to(app_person(), '{private}') END
$$;
-- Accounts whose transactions they can't see: those, and the ones showing a balance only.
CREATE FUNCTION app_closed_accounts() RETURNS uuid[]
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT CASE WHEN app_full_view() THEN '{}'::uuid[]
    ELSE accounts_closed_to(app_person(), '{balance_only,private}') END
$$;

-- Someone else's login when none of its accounts can be seen. One that has no account yet is
-- hidden too, as long as its person could sign in and say otherwise.
CREATE FUNCTION app_hidden_connections() RETURNS uuid[]
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT CASE WHEN app_full_view() THEN '{}'::uuid[] ELSE ARRAY(
    SELECT c.id FROM connection c LEFT JOIN person p ON p.id = c.person_id
    WHERE c.household_id = app_household() AND NOT COALESCE(p.user_id = app_user_id(), false)
      AND NOT EXISTS (SELECT 1 FROM provider_account_link l WHERE l.connection_id = c.id
                      AND NOT l.account_id = ANY (app_hidden_accounts()))
      AND (p.user_id IS NOT NULL
           OR EXISTS (SELECT 1 FROM provider_account_link l WHERE l.connection_id = c.id))
  ) END
$$;
-- Someone else's login with an account whose activity is hidden: its run counts would tell.
CREATE FUNCTION app_guarded_connections() RETURNS uuid[]
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT CASE WHEN app_full_view() THEN '{}'::uuid[] ELSE ARRAY(
    SELECT c.id FROM connection c LEFT JOIN person p ON p.id = c.person_id
    WHERE c.household_id = app_household() AND NOT COALESCE(p.user_id = app_user_id(), false)
      AND EXISTS (SELECT 1 FROM provider_account_link l WHERE l.connection_id = c.id
                  AND l.account_id = ANY (app_closed_accounts()))
  ) END
$$;

-- Which of these transactions are linked to one this person can't see (§3.3, transfers).
CREATE FUNCTION app_linked_out_of_sight(p_txns uuid[]) RETURNS SETOF uuid
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT mine.id FROM unnest(p_txns) AS mine(id) JOIN transfer_link l
    ON l.status = 'linked' AND mine.id IN (l.out_txn_id, l.in_txn_id)
  JOIN txn here ON here.id = mine.id
  JOIN txn there ON there.id = CASE WHEN l.out_txn_id = mine.id THEN l.in_txn_id
                                    ELSE l.out_txn_id END
  WHERE there.account_id = ANY (app_closed_accounts())
    AND NOT here.account_id = ANY (app_closed_accounts())
$$;

-- Does a logged action touch a row, a transfer or a rule this person can't see? Undo is then
-- refused, and other people's actions are not listed (§3.3).
CREATE FUNCTION app_edit_out_of_sight(p_edit uuid) RETURNS boolean
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT NOT app_full_view() AND (
    EXISTS (SELECT 1 FROM txn_annotation a JOIN txn t ON t.id = a.txn_id
            WHERE a.edit_id = p_edit AND t.account_id = ANY (app_closed_accounts()))
    OR EXISTS (SELECT 1 FROM ledger_edit e,
                 jsonb_array_elements(COALESCE(e.detail -> 'links', '[]')) AS k
               JOIN transfer_link l ON l.id = (k ->> 'id')::uuid
               JOIN txn t ON t.id IN (l.out_txn_id, l.in_txn_id)
               WHERE e.id = p_edit AND t.account_id = ANY (app_closed_accounts()))
    OR EXISTS (SELECT 1 FROM ledger_edit e JOIN rule r ON r.id = (e.detail ->> 'rule_id')::uuid
               WHERE e.id = p_edit AND r.person_id IS DISTINCT FROM app_person()
                 AND r.person_id IS NOT NULL)
    OR EXISTS (SELECT 1 FROM ledger_edit e WHERE e.id = p_edit
               AND (e.detail ->> 'account_id')::uuid = ANY (app_hidden_accounts())))
$$;

-- Rows an import brought in that this person can no longer see (undo is refused then).
CREATE FUNCTION app_import_out_of_sight(p_batch uuid) RETURNS boolean
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT EXISTS (SELECT 1 FROM raw_record r JOIN txn t ON r.id = ANY (t.raw_record_ids)
                 WHERE r.import_batch_id = p_batch AND t.connection_id = r.connection_id
                   AND t.account_id = ANY (app_closed_accounts()))
$$;

-- ───────────── questions the app asks about rows it may not read
-- How an account that `p_person` adds starts (§12.3): Private once two people sign in, unless
-- someone else added it for them, as they could not open it then.
CREATE FUNCTION app_new_account_level(p_person uuid) RETURNS visibility
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT CASE WHEN (SELECT count(*) FROM membership WHERE household_id = app_household()) > 1
      AND EXISTS (SELECT 1 FROM person WHERE id = p_person AND user_id IS NOT NULL)
      AND COALESCE(app_person(), p_person) = p_person
    THEN 'private'::visibility ELSE 'shared' END
$$;
-- Accounts that a login or file of `p_person` must not be matched with. A job answers for the
-- person whose login it is; anyone else only for themselves.
CREATE FUNCTION app_unmatchable_accounts(p_person uuid) RETURNS uuid[]
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT CASE WHEN app_full_view() THEN accounts_closed_to(p_person, '{balance_only,private}')
    ELSE app_closed_accounts() END
$$;
-- The import route of a child is used by several people, who don't see each other's files.
CREATE FUNCTION app_file_route(p_institution uuid, p_person uuid) RETURNS uuid
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT id FROM connection WHERE household_id = app_household() AND adapter = 'file'
    AND institution_id IS NOT DISTINCT FROM p_institution
    AND person_id IS NOT DISTINCT FROM p_person
$$;
CREATE FUNCTION app_next_import_seq(p_connection uuid) RETURNS bigint
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT COALESCE(max(seq), 0) + 1 FROM import_batch WHERE connection_id = p_connection
$$;
CREATE FUNCTION app_import_stands(p_batch uuid) RETURNS boolean
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT EXISTS (SELECT 1 FROM import_batch WHERE id = p_batch AND status = 'committed')
$$;
-- Files are stored once by content, so two people's copies of one statement share a blob.
CREATE FUNCTION app_blob_shared(p_blob text, p_document uuid) RETURNS boolean
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT EXISTS (SELECT 1 FROM document WHERE household_id = app_household()
                 AND blob_id = p_blob AND id <> p_document AND deleted_at IS NULL)
$$;

REVOKE ALL ON FUNCTION account_level(uuid), consent_is_personal(text), app_theirs_alone(uuid), account_level_derived(),
  account_sharing_changed(uuid), ownership_changed(), person_login_changed(), app_full_view(),
  app_person(), accounts_closed_to(uuid, visibility[]), app_hidden_accounts(),
  app_closed_accounts(), app_hidden_connections(), app_guarded_connections(),
  app_linked_out_of_sight(uuid[]), app_edit_out_of_sight(uuid), app_import_out_of_sight(uuid), app_new_account_level(uuid),
  app_unmatchable_accounts(uuid), app_file_route(uuid, uuid), app_next_import_seq(uuid),
  app_import_stands(uuid), app_blob_shared(text, uuid)
  FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_full_view(), consent_is_personal(text), app_theirs_alone(uuid), app_person(), app_hidden_accounts(),
  app_closed_accounts(), app_hidden_connections(), app_guarded_connections(),
  app_linked_out_of_sight(uuid[]), app_edit_out_of_sight(uuid), app_import_out_of_sight(uuid), app_new_account_level(uuid),
  app_unmatchable_accounts(uuid), app_file_route(uuid, uuid), app_next_import_seq(uuid),
  app_import_stands(uuid), app_blob_shared(text, uuid)
  TO dg_app;

-- ───────────── the policies
-- Restrictive: they only ever take rows away from hh_isolation. `(SELECT f())` runs once per
-- statement. A table's USING is also its check for new rows, so nothing can be filed where the
-- person can't look. Every policy is called person_view; a test lists the tables without one.
CREATE POLICY person_view ON account AS RESTRICTIVE TO dg_app
  USING (NOT id = ANY ((SELECT app_hidden_accounts())::uuid[]));
CREATE POLICY person_view ON account_ownership AS RESTRICTIVE TO dg_app
  USING (NOT account_id = ANY ((SELECT app_hidden_accounts())::uuid[]));
CREATE POLICY person_view ON provider_account_link AS RESTRICTIVE TO dg_app
  USING (NOT account_id = ANY ((SELECT app_hidden_accounts())::uuid[]));
CREATE POLICY person_view ON balance_observation AS RESTRICTIVE TO dg_app
  USING (NOT account_id = ANY ((SELECT app_hidden_accounts())::uuid[]));
CREATE POLICY person_view ON link_suggestion AS RESTRICTIVE TO dg_app
  USING (NOT new_account_id = ANY ((SELECT app_hidden_accounts())::uuid[])
    AND NOT candidate_account_id = ANY ((SELECT app_hidden_accounts())::uuid[]));

CREATE POLICY person_view ON txn AS RESTRICTIVE TO dg_app
  USING (NOT account_id = ANY ((SELECT app_closed_accounts())::uuid[]));
CREATE POLICY person_view ON data_quality_finding AS RESTRICTIVE TO dg_app
  USING (NOT account_id = ANY ((SELECT app_closed_accounts())::uuid[]));
-- Rows that hang off a transaction follow it; the inner read is under txn's own policy. Nothing
-- is looked up while no account is closed to this person.
CREATE POLICY person_view ON txn_annotation AS RESTRICTIVE TO dg_app
  USING ((SELECT app_closed_accounts() = '{}')
    OR EXISTS (SELECT 1 FROM txn t WHERE t.id = txn_id));
CREATE POLICY person_view ON txn_split AS RESTRICTIVE TO dg_app
  USING ((SELECT app_closed_accounts() = '{}')
    OR EXISTS (SELECT 1 FROM txn t WHERE t.id = txn_id));
CREATE POLICY person_view ON txn_enrichment AS RESTRICTIVE TO dg_app
  USING ((SELECT app_closed_accounts() = '{}')
    OR EXISTS (SELECT 1 FROM txn t WHERE t.id = txn_id));
CREATE POLICY person_view ON budget_pick AS RESTRICTIVE TO dg_app
  USING ((SELECT app_closed_accounts() = '{}')
    OR EXISTS (SELECT 1 FROM txn t WHERE t.id = txn_id));
CREATE POLICY person_view ON txn_duplicate_review AS RESTRICTIVE TO dg_app
  USING ((SELECT app_closed_accounts() = '{}')
    OR (EXISTS (SELECT 1 FROM txn t WHERE t.id = txn_id)
        AND EXISTS (SELECT 1 FROM txn t WHERE t.id = duplicate_of_txn_id)));
-- A transfer is seen, and changed, by someone who sees both sides.
CREATE POLICY person_view ON transfer_link AS RESTRICTIVE TO dg_app
  USING ((SELECT app_closed_accounts() = '{}')
    OR (EXISTS (SELECT 1 FROM txn t WHERE t.id = out_txn_id)
        AND EXISTS (SELECT 1 FROM txn t WHERE t.id = in_txn_id)));
CREATE POLICY person_view ON ledger_edit AS RESTRICTIVE TO dg_app
  USING ((SELECT app_full_view()) OR actor = 'user:' || app_user_id()::text
    OR NOT app_edit_out_of_sight(id));

CREATE POLICY person_view ON connection AS RESTRICTIVE TO dg_app
  USING (NOT id = ANY ((SELECT app_hidden_connections())::uuid[]));
CREATE POLICY person_view ON sync_run AS RESTRICTIVE TO dg_app
  USING (NOT connection_id = ANY ((SELECT app_hidden_connections())::uuid[]));
CREATE POLICY person_view ON raw_record AS RESTRICTIVE TO dg_app
  USING (NOT connection_id = ANY ((SELECT app_hidden_connections())::uuid[]));
CREATE POLICY person_view ON email_route AS RESTRICTIVE TO dg_app
  USING (NOT connection_id = ANY ((SELECT app_hidden_connections())::uuid[]));

-- A file belongs to the person who uploaded it, a link session to the one connecting.
CREATE POLICY person_view ON import_batch AS RESTRICTIVE TO dg_app
  USING ((SELECT app_full_view()) OR created_by = 'user:' || app_user_id()::text);
CREATE POLICY person_view ON document AS RESTRICTIVE TO dg_app
  USING ((SELECT app_full_view()) OR uploaded_by = 'user:' || app_user_id()::text);
CREATE POLICY person_view ON extraction AS RESTRICTIVE TO dg_app
  USING ((SELECT app_full_view())
    OR EXISTS (SELECT 1 FROM document d WHERE d.id = document_id));
CREATE POLICY person_view ON link_session AS RESTRICTIVE TO dg_app
  USING ((SELECT app_full_view()) OR user_id = app_user_id());
-- Two people may each upload the same joint statement; neither is told of the other's.
DROP INDEX document_content;
CREATE UNIQUE INDEX document_content ON document (household_id, uploaded_by, content_hmac)
  WHERE deleted_at IS NULL;

-- A personal rule, or one that names an account this person can't see.
CREATE POLICY person_view ON rule AS RESTRICTIVE TO dg_app
  USING ((SELECT app_full_view())
    OR ((person_id IS NULL OR person_id = (SELECT app_person()))
        AND NOT COALESCE(conditions -> 'accounts', '[]')
          ?| (SELECT app_hidden_accounts()::text[])));
CREATE POLICY person_view ON consent AS RESTRICTIVE TO dg_app
  USING (NOT (consent_is_personal(kind) AND app_theirs_alone(person_id)));
-- Claude's answers are keyed by a purchase's wording, with no account to check.
CREATE POLICY person_view ON category_suggestion AS RESTRICTIVE TO dg_app
  USING ((SELECT app_full_view()));

-- ───────────── /v1/sync: say whose change it is, so a hidden one is left out (§3.3)
ALTER TABLE sync_change
  ADD COLUMN account_id UUID,
  ADD COLUMN other_account_id UUID,   -- the second side of a link suggestion or duplicate
  ADD COLUMN connection_id UUID,
  ADD COLUMN person_id UUID;          -- set when the change is this person's alone
-- The log so far doesn't say; start it over. Every phone reloads once.
TRUNCATE sync_change;
SELECT sync_rotate_epoch();

CREATE OR REPLACE FUNCTION sync_log() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
  entity text := TG_ARGV[0];
  hh_col text := TG_ARGV[1];
  key_cols text[] := TG_ARGV[2:];
  r jsonb;
  k jsonb;
  place uuid[];
  prev jsonb := NULL;
  prev_place uuid[];
BEGIN
  FOREACH r IN ARRAY CASE TG_OP
      WHEN 'INSERT' THEN ARRAY[to_jsonb(NEW)]
      WHEN 'DELETE' THEN ARRAY[to_jsonb(OLD)]
      ELSE ARRAY[to_jsonb(OLD), to_jsonb(NEW)] END LOOP
    SELECT jsonb_object_agg(c, r -> c) INTO k FROM unnest(key_cols) AS c;
    place := CASE entity
      WHEN 'account' THEN ARRAY[(r ->> 'id')::uuid, NULL, NULL, NULL]
      WHEN 'link_suggestion' THEN ARRAY[(r ->> 'new_account_id')::uuid,
        (r ->> 'candidate_account_id')::uuid, NULL, NULL]
      WHEN 'txn_duplicate_review' THEN ARRAY[
        (SELECT t.account_id FROM txn t WHERE t.id = (r ->> 'txn_id')::uuid),
        (SELECT t.account_id FROM txn t WHERE t.id = (r ->> 'duplicate_of_txn_id')::uuid),
        NULL, NULL]
      WHEN 'connection' THEN ARRAY[NULL, NULL, (r ->> 'id')::uuid, NULL]
      WHEN 'sync_run' THEN ARRAY[NULL, NULL, (r ->> 'connection_id')::uuid, NULL]
      WHEN 'consent' THEN ARRAY[NULL, NULL, NULL,
        CASE WHEN consent_is_personal(r ->> 'kind') THEN (r ->> 'person_id')::uuid END]
      ELSE ARRAY[(r ->> 'account_id')::uuid, NULL, NULL, NULL] END;
    -- An update that keeps the key logs it once, unless the row moved to another account: then
    -- those who saw it in the old one must hear of it too.
    IF prev IS NULL OR k <> prev OR place IS DISTINCT FROM prev_place THEN
      INSERT INTO sync_change (household_id, entity, entity_key, account_id, other_account_id,
        connection_id, person_id)
      VALUES (CASE WHEN hh_col = '' THEN NULL ELSE (r ->> hh_col)::uuid END, entity, k,
        place[1], place[2], place[3], place[4]);
      -- A login appears to others with its first visible account.
      IF entity = 'provider_account_link' THEN
        INSERT INTO sync_change (household_id, entity, entity_key, connection_id)
        VALUES ((r ->> hh_col)::uuid, 'connection',
          jsonb_build_object('id', r -> 'connection_id'), (r ->> 'connection_id')::uuid);
      END IF;
    END IF;
    prev := k;
    prev_place := place;
  END LOOP;
  RETURN NULL;
END $$;

CREATE POLICY person_view ON sync_change AS RESTRICTIVE FOR SELECT TO dg_app
  USING ((account_id IS NULL OR NOT account_id = ANY (CASE
        WHEN entity IN ('txn', 'txn_duplicate_review', 'data_quality_finding')
        THEN (SELECT app_closed_accounts())::uuid[]
        ELSE (SELECT app_hidden_accounts())::uuid[] END))
    AND (other_account_id IS NULL OR NOT other_account_id = ANY (CASE
        WHEN entity = 'txn_duplicate_review' THEN (SELECT app_closed_accounts())::uuid[]
        ELSE (SELECT app_hidden_accounts())::uuid[] END))
    AND (connection_id IS NULL
         OR NOT connection_id = ANY ((SELECT app_hidden_connections())::uuid[]))
    AND (person_id IS NULL OR NOT app_theirs_alone(person_id)));
