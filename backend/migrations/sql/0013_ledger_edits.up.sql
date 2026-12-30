-- 0013_ledger_edits (docs/specs/M1.8.md §15): edits, rules and review, M1.8 PR 2.
-- The tables came with 0012; this adds what building the edits showed was missing.

-- A rule made without "apply to past" only decides rows that arrive after it. NULL: every row.
ALTER TABLE rule ADD COLUMN applies_since TIMESTAMPTZ;

-- Ops > Sync splits Claude spend by purpose (a code, never content).
GRANT SELECT (purpose) ON llm_usage TO dg_ops;
