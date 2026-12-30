"""Load the bank wording patterns (refdata/descriptor_patterns.yaml; docs/specs/M1.8.md §3.1).

They ship with the code rather than in a table: they are product logic that changes with the
categorization engine, hold nothing about a household, and nothing else refers to them by id.
"""

from __future__ import annotations

from functools import lru_cache
from importlib import resources
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from dollarguru.contexts.ledger.application.accounts import ACCOUNT_KINDS
from dollarguru.engines.categorize import Pattern
from dollarguru.engines.merchant_names import words
from dollarguru.engines.transfers import Evidence

FILE = "descriptor_patterns.yaml"


class PatternSeed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$")]
    any: Annotated[tuple[str, ...], Field(min_length=1)]
    category: str | None
    evidence: Evidence
    direction: Literal["in", "out"] | None = None
    accounts: tuple[str, ...] = ()
    merchant: bool = False
    first: bool = False

    @model_validator(mode="after")
    def _well_formed(self) -> Self:
        bad = [p for p in self.any if not p or p != words(p)]
        if bad:
            raise ValueError(f"pattern {self.key}: write phrases as {[words(p) for p in bad]}")
        if not set(self.accounts) <= ACCOUNT_KINDS:
            raise ValueError(f"pattern {self.key}: unknown account kind")
        return self


class PatternFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    patterns: tuple[PatternSeed, ...]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        keys = [p.key for p in self.patterns]
        if len(set(keys)) != len(keys):
            raise ValueError("a pattern key appears twice")
        return self


def parse_patterns(text: str) -> tuple[Pattern, ...]:
    return tuple(
        Pattern(
            key=p.key,
            phrases=p.any,
            category=p.category,
            evidence=p.evidence,
            direction=p.direction,
            accounts=frozenset(p.accounts),
            names_merchant=p.merchant,
            first=p.first,
        )
        for p in PatternFile.model_validate(yaml.safe_load(text)).patterns
    )


@lru_cache(maxsize=1)
def packaged_patterns() -> tuple[Pattern, ...]:
    return parse_patterns(
        (resources.files("dollarguru.refdata") / FILE).read_text(encoding="utf-8")
    )
