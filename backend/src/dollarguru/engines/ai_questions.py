"""What may be asked of Claude about a transaction, and nothing more (docs/specs/M1.8.md §3.5).

Pure. `question` turns a row into the only three things that ever leave the server: the cleaned
description, money in or out, and the kind of account. It returns None for every row that must
not be asked about: linked or worded as a transfer, e-Transfer, cheque or pay (those have a bank
wording pattern, or a provider code saying so), rows a rule or merchant already decides, and
descriptions that hold a household member's name.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from dollarguru.engines.categorize import RowFacts, Signals
from dollarguru.engines.merchant_names import words

ENGINE_VERSION = "ai_questions/1"
# A provider that says "transfer" or "income", even unsure, often means a person or an employer.
_PRIVATE_CODES = ("TRANSFER_", "INCOME")
_MIN_LETTERS = 3
_MAX_LENGTH = 60
_LONG_NUMBER = 4  # digits: a card fragment, phone or reference number


@dataclass(frozen=True, slots=True, order=True)
class Question:
    descriptor: str
    direction: str  # in | out
    account_kind: str


def private_words(names: Iterable[str]) -> frozenset[str]:
    """Every word of the household members' names, in `words` form; initials are too common."""
    return frozenset(w for n in names for w in words(n).split() if len(w) > 1)


def question(facts: RowFacts, signals: Signals, private: frozenset[str]) -> Question | None:
    """The question for a row that nothing else recognized, or None when it must not be asked."""
    merchant = signals.merchant
    if signals.pattern is not None or signals.provider_category is not None or merchant is None:
        return None
    if merchant.system is not None and merchant.system.category is not None:
        return None
    if (facts.provider_category or "").startswith(_PRIVATE_CODES):
        return None
    # The raw wording counts too: the clean name may have dropped the part that names someone.
    said = {w for text in (*facts.wordings, facts.provider_merchant or "") for w in _split(text)}
    if said & private:
        return None
    kept = [t for t in _split(merchant.name) if sum(c.isdigit() for c in t) < _LONG_NUMBER]
    descriptor = " ".join(kept)[:_MAX_LENGTH].strip()
    if sum(c.isalpha() for c in descriptor) < _MIN_LETTERS:
        return None
    return Question(descriptor, "out" if facts.amount.is_negative() else "in", facts.account_kind)


def _split(text: str) -> list[str]:
    return words(text).split()
