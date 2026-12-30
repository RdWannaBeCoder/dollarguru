"""The sentences that explain a category or a rule (docs/specs/M1.8.md §3.8)."""

from __future__ import annotations

from uuid import UUID

import pytest

from dollarguru.contexts.ledger.application.search import explain
from dollarguru.engines.categorize import Step

RULE = UUID(int=7)


@pytest.mark.parametrize("step", [s.value for s in Step])
def test_every_step_is_explained(step: str) -> None:
    said = explain(step, None, {})
    assert said
    assert said != "Categorized automatically"


def test_explanations() -> None:
    assert explain(None, None, {}) == "Not categorized yet"
    assert "When coffee" in explain("rule", f"rule:{RULE}", {RULE: "When coffee: set Dining"})
    assert explain("rule", "rule:broken", {})
    assert explain("rule", f"rule:{RULE}", {})
    assert explain("later_step", "x", {}) == "Categorized automatically"
