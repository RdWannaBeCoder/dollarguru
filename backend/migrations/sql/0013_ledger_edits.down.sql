-- Undo 0013_ledger_edits. Rules made without "apply to past" apply to every row again.
REVOKE SELECT (purpose) ON llm_usage FROM dg_ops;
ALTER TABLE rule DROP COLUMN applies_since;
