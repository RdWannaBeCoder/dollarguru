-- 0015_budgets (docs/specs/M1.9.md §6): what a person decides about a budget.
--
-- Only decisions are stored: the plan, each change to it, and transactions added or taken out by
-- hand. What was spent is worked out from the ledger when a budget is read, so nothing here can
-- go stale. No new database role.

CREATE TABLE budget (
  id UUID PRIMARY KEY,
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 80),
  period_type TEXT NOT NULL CHECK (period_type IN (
    'monthly', 'quarterly', 'annual', 'biweekly', 'semimonthly', 'event')),
  start_on DATE NOT NULL,                 -- the first day of the first period
  end_on DATE,                            -- the last day of the last one
  second_day SMALLINT CHECK (second_day BETWEEN 1 AND 31),  -- semimonthly: the other day
  on_home BOOLEAN NOT NULL DEFAULT false,
  archived_at TIMESTAMPTZ,
  created_by TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (id, household_id),
  CHECK (end_on IS NULL OR end_on >= start_on),
  CHECK (period_type <> 'event' OR end_on IS NOT NULL),
  CHECK ((period_type = 'semimonthly') = (second_day IS NOT NULL)),
  CHECK (NOT on_home OR archived_at IS NULL)
);
CREATE INDEX budget_of_household ON budget (household_id, created_at);
CREATE UNIQUE INDEX budget_one_on_home ON budget (household_id) WHERE on_home;

-- Every change is a new version; none is edited, so past periods keep the plan they had.
CREATE TABLE budget_version (
  budget_id UUID NOT NULL,
  version INTEGER NOT NULL CHECK (version >= 1),
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  applies_from DATE NOT NULL,             -- the first day of a period
  only_period BOOLEAN NOT NULL DEFAULT false,
  total_minor BIGINT NOT NULL CHECK (total_minor >= 0),
  currency CHAR(3) NOT NULL REFERENCES currency(code),
  filter JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(filter) = 'object'),
  thresholds SMALLINT[] NOT NULL DEFAULT '{80,100}',
  rest_rollover TEXT NOT NULL DEFAULT 'none'
    CHECK (rest_rollover IN ('none', 'unused', 'overspent', 'both')),
  rest_cap_minor BIGINT CHECK (rest_cap_minor >= 0),
  author TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (budget_id, version),
  UNIQUE (budget_id, version, household_id),
  CHECK (version > 1 OR NOT only_period),
  FOREIGN KEY (budget_id, household_id) REFERENCES budget(id, household_id) ON DELETE CASCADE
);

CREATE TABLE budget_line (
  budget_id UUID NOT NULL,
  version INTEGER NOT NULL,
  line_id UUID NOT NULL,                  -- kept across versions, so rollover stays with it
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  position SMALLINT NOT NULL,
  name TEXT CHECK (length(name) BETWEEN 1 AND 80),
  planned_minor BIGINT NOT NULL CHECK (planned_minor >= 0),
  rollover TEXT NOT NULL DEFAULT 'none'
    CHECK (rollover IN ('none', 'unused', 'overspent', 'both')),
  cap_minor BIGINT CHECK (cap_minor >= 0),
  PRIMARY KEY (budget_id, version, line_id),
  UNIQUE (budget_id, version, line_id, household_id),
  FOREIGN KEY (budget_id, version, household_id)
    REFERENCES budget_version(budget_id, version, household_id) ON DELETE CASCADE
);

-- The primary key puts a category in at most one line of a plan, so no split counts twice.
CREATE TABLE budget_line_category (
  budget_id UUID NOT NULL,
  version INTEGER NOT NULL,
  category_id UUID NOT NULL REFERENCES category(id),
  line_id UUID NOT NULL,
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  PRIMARY KEY (budget_id, version, category_id),
  FOREIGN KEY (budget_id, version, line_id, household_id)
    REFERENCES budget_line(budget_id, version, line_id, household_id) ON DELETE CASCADE
);
-- The same guard as a split's category: a system category or one of the same household.
CREATE TRIGGER budget_line_category_check
  BEFORE INSERT OR UPDATE OF category_id ON budget_line_category
  FOR EACH ROW EXECUTE FUNCTION txn_split_category_check();

CREATE TABLE budget_pick (
  budget_id UUID NOT NULL,
  txn_id UUID NOT NULL,
  household_id UUID NOT NULL REFERENCES household(id) ON DELETE CASCADE,
  included BOOLEAN NOT NULL,
  count_on DATE,                          -- counts in the period that has this day
  author TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (budget_id, txn_id),
  CHECK (included OR count_on IS NULL),
  FOREIGN KEY (budget_id, household_id) REFERENCES budget(id, household_id) ON DELETE CASCADE,
  FOREIGN KEY (txn_id, household_id) REFERENCES txn(id, household_id) ON DELETE CASCADE
);
CREATE INDEX budget_pick_txn ON budget_pick (txn_id);

DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['budget', 'budget_version', 'budget_line', 'budget_line_category',
                           'budget_pick'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format($p$CREATE POLICY hh_isolation ON %I
                     USING (household_id = app_household())
                     WITH CHECK (household_id = app_household())$p$, t);
  END LOOP;
END $$;

GRANT SELECT, INSERT ON budget_version, budget_line, budget_line_category TO dg_app;
GRANT SELECT, INSERT, UPDATE (name, on_home, archived_at) ON budget TO dg_app;
GRANT SELECT, INSERT, DELETE, UPDATE (included, count_on, author, created_at) ON budget_pick TO dg_app;
