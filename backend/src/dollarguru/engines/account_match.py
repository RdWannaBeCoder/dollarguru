"""Which ledger account a newly seen provider account belongs to (FR-323; spec §3.6).

Pure. A provider account links to an existing ledger account only on an exact match (same
institution, currency, kind and mask, and no link from the same adapter yet), so a second route
for the same chequing account (Plaid, then a CSV fallback) keeps one account and its history.
Anything weaker creates a new account and proposes the link for the user to accept.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

ENGINE_VERSION = "account_match/1"


@dataclass(frozen=True, slots=True)
class SeenAccount:
    institution_id: UUID | None
    currency: str
    kind: str
    mask: str | None


@dataclass(frozen=True, slots=True)
class LedgerAccount:
    account_id: UUID
    institution_id: UUID | None
    currency: str
    kind: str
    masks: frozenset[str]  # masks of every link it already has
    adapters: frozenset[str]  # adapters that already link to it
    closed: bool = False


@dataclass(frozen=True, slots=True)
class Match:
    link_to: UUID | None  # an exact match: link to this account
    suggest: tuple[UUID, ...]  # weaker candidates to offer as "is this the same account?"


def match(seen: SeenAccount, adapter: str, accounts: Sequence[LedgerAccount]) -> Match:
    candidates = [
        a
        for a in accounts
        if not a.closed
        and seen.institution_id is not None
        and a.institution_id == seen.institution_id
        and a.currency == seen.currency
        and adapter not in a.adapters
    ]
    exact = [a for a in candidates if a.kind == seen.kind and seen.mask and seen.mask in a.masks]
    if len(exact) == 1:
        return Match(exact[0].account_id, ())
    weaker = sorted(str(a.account_id) for a in candidates)
    return Match(None, tuple(UUID(x) for x in weaker))
