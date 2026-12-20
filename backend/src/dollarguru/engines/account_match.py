"""Which ledger account a newly seen provider account belongs to (FR-323; spec §3.6).

Pure. A provider account links to an existing ledger account only on an exact match (same
institution, currency, kind and mask, and no link from the same adapter yet), so a second route
for the same chequing account (Plaid, then a CSV fallback) keeps one account and its history.
Anything weaker creates a new account and proposes the link for the user to accept.

Joint accounts seen through two logins (docs/specs/M1.3.md §3.6): when the exact match is
already linked from another *live* connection of the same adapter (two people's Plaid Items
both returning the joint chequing account), the new route becomes a `secondary` link to that
account instead of a second account. Its records are stored but not projected, so nothing is
counted twice; it takes over if the primary route stops working.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

ENGINE_VERSION = "account_match/2"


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
    # Adapters with a live link to it from a connection that can be shadowed (not `file`, not
    # disabled): a new route of one of these becomes a secondary link.
    live_adapters: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Match:
    link_to: UUID | None  # an exact match: link to this account
    suggest: tuple[UUID, ...]  # weaker candidates to offer as "is this the same account?"
    secondary: bool = False  # link_to is already served by another live route of this adapter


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
    shadowed = [
        a
        for a in accounts
        if not a.closed
        and seen.institution_id is not None
        and a.institution_id == seen.institution_id
        and a.currency == seen.currency
        and a.kind == seen.kind
        and seen.mask
        and seen.mask in a.masks
        and adapter in a.live_adapters
    ]
    if not exact and len(shadowed) == 1:
        return Match(shadowed[0].account_id, (), secondary=True)
    weaker = sorted(str(a.account_id) for a in candidates)
    return Match(None, tuple(UUID(x) for x in weaker))
