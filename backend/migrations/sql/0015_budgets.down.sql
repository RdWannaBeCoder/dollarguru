-- Undo 0015_budgets: every budget, its history and its hand-made choices are lost.
DROP TABLE budget_pick;
DROP TABLE budget_line_category;
DROP TABLE budget_line;
DROP TABLE budget_version;
DROP TABLE budget;
