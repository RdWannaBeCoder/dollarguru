"""Duplicate and pending→posted matching for projected transactions (FR-003, FR-007).

Pure and deterministic: similarity is a character-bigram Dice coefficient computed with integers
and returned as a `Decimal`, so no float ever enters a score. The thresholds are product
heuristics (docs/specs/M1.1.md §3.5), not statutory numbers.

- Exact re-sends never get here: a raw record with the same identity is stored once.
- A pending transaction is *superseded* by the posted one it turned into.
- A *suspected duplicate* (same account, same amount, close dates, similar description, but a
  different raw identity) is held for the user to confirm or dismiss. Nothing is deleted.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

from dollarguru.core.money import Money

ENGINE_VERSION = "dedupe/2"
# Statement-import row ids (M1.2 §3.5) already count identical rows on one day, so two rows of
# one import route with different ids are two real transactions (two $4.50 coffees), never a
# duplicate of each other.
FILE_ID_PREFIX = "file:"

PENDING_MAX_DAYS = 7  # a card authorization usually posts within a few business days
# A posted amount may differ from the authorization (tips, fuel pre-authorizations): within 20%
# of the pending amount, or 20 major units, whichever is larger.
PENDING_AMOUNT_PCT = Decimal("0.20")
PENDING_AMOUNT_FIXED_MAJOR = 20
PENDING_MIN_SIMILARITY = Decimal("0.6")

DUPLICATE_MAX_DAYS = 3
DUPLICATE_MIN_SIMILARITY = Decimal("0.8")

_NOISE = re.compile(r"[^0-9a-z]+")
# Reference numbers and card fragments change between sources for the same purchase.
_REFERENCE = re.compile(r"^(?=.*\d)[0-9a-z#*-]{6,}$|^\d+$")


def normalize_description(text: str) -> str:
    """Lower-case words with reference-like tokens (long ids, bare numbers) removed."""
    tokens = _NOISE.sub(" ", text.casefold()).split()
    return " ".join(t for t in tokens if not _REFERENCE.match(t))


_BIGRAM = 2


def _bigrams(text: str) -> Counter[str]:
    squashed = text.replace(" ", "")
    if len(squashed) < _BIGRAM:
        return Counter([squashed]) if squashed else Counter()
    return Counter(squashed[i : i + 2] for i in range(len(squashed) - 1))


def similarity(a: str, b: str) -> Decimal:
    """Dice coefficient of the normalized descriptions' bigrams, in [0, 1], 3 decimals."""
    left, right = _bigrams(normalize_description(a)), _bigrams(normalize_description(b))
    total = sum(left.values()) + sum(right.values())
    if total == 0:
        return Decimal(1)
    common = sum((left & right).values())
    return (Decimal(2 * common) / Decimal(total)).quantize(Decimal("0.001"))


def dedupe_key(account_id: UUID, posted_on: date | None, amount: Money, description: str) -> str:
    """The `txn.dedupe_key` index value: account, date, amount and normalized description."""
    day = posted_on.isoformat() if posted_on else "pending"
    raw = f"{account_id}|{day}|{amount.amount_minor}|{amount.currency.code}|"
    raw += normalize_description(description)
    return hashlib.sha256(raw.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Candidate:
    """What matching needs to know about one projected transaction."""

    txn_id: UUID
    account_id: UUID
    amount: Money
    description: str
    posted_on: date | None  # None while pending
    authorized_on: date | None
    identity: str  # connection + external id: two rows with the same identity are one fact
    pending_ref: str | None = None  # the provider's id of the pending row this one replaces
    external_id: str = ""

    @property
    def pending(self) -> bool:
        return self.posted_on is None

    @property
    def day(self) -> date | None:
        return self.posted_on or self.authorized_on


def _amount_close(pending: Money, posted: Money) -> bool:
    if pending.currency != posted.currency:
        return False
    if (pending.amount_minor < 0) != (posted.amount_minor < 0):
        return False
    diff = abs(pending.amount_minor - posted.amount_minor)
    pct = (Decimal(abs(pending.amount_minor)) * PENDING_AMOUNT_PCT).to_integral_value()
    fixed = PENDING_AMOUNT_FIXED_MAJOR * 10**pending.currency.minor_units
    return diff <= max(int(pct), fixed)


def match_pending(posted: Candidate, pendings: Iterable[Candidate]) -> UUID | None:
    """The pending transaction `posted` replaces, if any.

    First the provider's own link (`pending_ref`); otherwise the best heuristic match on the
    same account: close amount, posted 0-7 days after authorization, similar description. Ties
    break on the smaller amount difference, then the earlier authorization, then the id.
    """
    pool = [p for p in pendings if p.pending and p.account_id == posted.account_id]
    if posted.pending_ref is not None:
        for p in pool:
            if p.external_id == posted.pending_ref:
                return p.txn_id
    if posted.posted_on is None:
        return None
    scored: list[tuple[int, date, str, UUID]] = []
    for p in pool:
        day = p.authorized_on
        if day is None or not 0 <= (posted.posted_on - day).days <= PENDING_MAX_DAYS:
            continue
        if not _amount_close(p.amount, posted.amount):
            continue
        if similarity(p.description, posted.description) < PENDING_MIN_SIMILARITY:
            continue
        diff = abs(p.amount.amount_minor - posted.amount.amount_minor)
        scored.append((diff, day, str(p.txn_id), p.txn_id))
    return min(scored)[3] if scored else None


@dataclass(frozen=True, slots=True)
class SuspectedDuplicate:
    txn_id: UUID  # the newer row, held out of totals
    duplicate_of: UUID
    score: Decimal


def _same_file_route(a: Candidate, b: Candidate) -> bool:
    return (
        a.external_id.startswith(FILE_ID_PREFIX)
        and b.external_id.startswith(FILE_ID_PREFIX)
        and a.identity.split("|", 1)[0] == b.identity.split("|", 1)[0]
    )


def suspected_duplicates(
    new: Candidate, existing: Sequence[Candidate], decided: frozenset[tuple[UUID, UUID]]
) -> list[SuspectedDuplicate]:
    """Rows `new` may duplicate: same account and amount, both posted or both pending, dates
    within 3 days, description similarity >= 0.8, different raw identity.

    `decided` holds (txn, duplicate_of) pairs the user already confirmed or dismissed, so a
    re-projection never asks again.
    """
    out: list[SuspectedDuplicate] = []
    for old in existing:
        if old.txn_id == new.txn_id or old.identity == new.identity:
            continue
        if _same_file_route(old, new):
            continue
        if old.account_id != new.account_id or old.amount != new.amount:
            continue
        if old.pending != new.pending or old.day is None or new.day is None:
            continue
        if abs((new.day - old.day).days) > DUPLICATE_MAX_DAYS:
            continue
        score = similarity(old.description, new.description)
        if score < DUPLICATE_MIN_SIMILARITY or (new.txn_id, old.txn_id) in decided:
            continue
        out.append(SuspectedDuplicate(new.txn_id, old.txn_id, score))
    return sorted(out, key=lambda d: (-d.score, str(d.duplicate_of)))
