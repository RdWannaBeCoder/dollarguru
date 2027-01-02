"""Give every transaction a category and link transfers (FR-020, FR-025; M1.8 §3.1, §3.3).

`classify` runs in one household transaction, holding the household's ledger lock, after any
change to its transactions. It reads the changed days with a margin, asks the pure engines, and
writes only what differs, so running it twice changes nothing. A row whose current version is a
person's is never re-decided and never linked automatically.

Links are looked at first and everywhere, not just in the changed days: when one side was
removed, replaced or changed amount, the link breaks and the other side is decided again.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.ledger.application.events import Places
from dollarguru.contexts.ledger.application.versions import PERSON, Split, Version, VersionStore
from dollarguru.contexts.ledger.application.wording import packaged_patterns
from dollarguru.core.engine import EngineResult
from dollarguru.core.money import Money
from dollarguru.engines import categorize, plaid_mapping, transfers
from dollarguru.engines.ai_questions import Question, private_words, question
from dollarguru.engines.categorize import (
    TRANSFER,
    UNCATEGORIZED,
    Decision,
    Link,
    PatternIndex,
    RowFacts,
    Signals,
    Step,
)
from dollarguru.engines.merchant_names import MerchantIndex, SystemMerchant
from dollarguru.engines.rules import Rule, RuleError, parse_rule
from dollarguru.engines.transfers import AccountFacts, Leg, Pair

AUTHOR = "system:categorizer"
# Rows this far around the changed days are read, so a group of look-alike transfers that
# touches them is seen whole.
MARGIN = timedelta(days=30)
REACH = timedelta(days=transfers.WINDOW_DAYS)

type Span = tuple[date, date]


class ReferenceDataError(LookupError):
    """The category tables lack keys the engines use: run `make refdata`."""


@dataclass(frozen=True, slots=True)
class CategoryRow:
    category_id: UUID
    key: str | None  # None: the household's own
    group: str
    name: str = ""
    archived: bool = False
    parent_id: UUID | None = None

    @property
    def ref(self) -> str:
        """How rules and decisions name it."""
        return self.key or str(self.category_id)


@dataclass(frozen=True, slots=True)
class RuleRow:
    rule_id: UUID
    conditions: Mapping[str, object]
    actions: Mapping[str, object]
    since: datetime | None = None
    person_id: UUID | None = None  # one person's own; it acts only on accounts closed to others


@dataclass(frozen=True, slots=True)
class Closed:
    """Accounts whose activity not everyone sees, each with the owners who can sign in and see
    it (M1.12 §3.3). Every other account is open to the whole household."""

    owners: Mapping[UUID, frozenset[UUID]] = field(default_factory=dict[UUID, frozenset[UUID]])

    def __contains__(self, account_id: object) -> bool:
        return account_id in self.owners

    def belongs_to(self, account_id: UUID, person_id: UUID | None) -> bool:
        return person_id in self.owners.get(account_id, ())

    def seen_together(self, a: UUID, b: UUID) -> bool:
        """Does anyone see the activity of both?"""
        if a not in self.owners or b not in self.owners:
            return True
        return bool(self.owners[a] & self.owners[b])

    def hidden_from(self, source: UUID, target: UUID) -> bool:
        """Does someone who sees `source` not see `target`?"""
        if target not in self.owners:
            return False
        return source not in self.owners or not self.owners[source] <= self.owners[target]


EVERYTHING_OPEN = Closed()


@dataclass(frozen=True, slots=True)
class Suggestions:
    """Claude's cached answers, and where they may be used (empty while it is switched off)."""

    accounts: frozenset[UUID] = frozenset()  # every owner with a login agreed; not opted out
    names: tuple[str, ...] = ()  # household members: descriptions with these are never asked
    answers: Mapping[Question, UUID | None] = field(default_factory=dict[Question, UUID | None])


@dataclass(frozen=True, slots=True)
class Reference:
    categories: Sequence[CategoryRow]
    merchants: Sequence[tuple[UUID, SystemMerchant]]
    rules: Sequence[RuleRow]  # active, in the household's order
    accounts: Mapping[UUID, AccountFacts]
    suggestions: Suggestions = field(default_factory=Suggestions)
    closed: Closed = EVERYTHING_OPEN


@dataclass(frozen=True, slots=True)
class CurrentVersion:
    version: int
    step: str
    reason: str | None
    needs_review: bool
    tags: tuple[str, ...]
    excluded: bool
    business: bool
    category_ids: tuple[UUID, ...]
    total_minor: int
    note: str | None = None


@dataclass(frozen=True, slots=True)
class LedgerRow:
    """A current transaction: not voided, replaced or held as a possible duplicate."""

    txn_id: UUID
    account_id: UUID
    amount: Money
    posted_on: date | None
    day: date | None  # posted, else authorized
    description: str
    source: str
    kind: str
    merchant_id: UUID | None
    bank_description: str | None
    provider_merchant: str | None
    provider_category: str | None
    provider_confidence: str | None
    current: CurrentVersion | None
    arrived_at: datetime | None = None  # when the household first had the row

    @property
    def edited(self) -> bool:
        return self.current is not None and self.current.step == PERSON


@dataclass(frozen=True, slots=True)
class LinkRow:
    pair: Pair
    status: str  # linked | suggested | rejected


@dataclass(frozen=True, slots=True)
class BrokenLink:
    txn_id: UUID
    day: date | None


@dataclass(frozen=True, slots=True)
class RowUpdate:
    txn_id: UUID
    kind: str
    merchant_id: UUID | None


@dataclass(frozen=True, slots=True)
class MerchantUpdate:
    txn_id: UUID
    key: str | None
    name: str | None


class ClassifyStore(VersionStore, Places, Protocol):
    async def reference(self) -> Reference: ...
    async def break_links(self) -> list[BrokenLink]:
        """End links and suggestions whose sides no longer match, wherever they are; returns
        the sides that are still current rows."""
        ...

    async def rows(self, spans: Sequence[Span]) -> list[LedgerRow]:
        """Current rows with a day in any span, and those without a day."""
        ...

    async def links(self, txn_ids: Sequence[UUID]) -> list[LinkRow]:
        """Links that are not broken, with either side in `txn_ids`."""
        ...

    async def add_links(self, pairs: Sequence[tuple[Pair, Decimal]], status: str) -> None:
        """A pair that was only suggested before becomes `status`."""
        ...

    async def drop_suggestions(self, pairs: Sequence[Pair]) -> None: ...
    async def save_merchants(self, updates: Sequence[MerchantUpdate]) -> None: ...
    async def update_rows(self, updates: Sequence[RowUpdate]) -> None: ...
    async def count_rule_hits(self, hits: Mapping[UUID, int], at: datetime) -> None: ...


@dataclass(slots=True)
class ClassifyReport:
    decided: int = 0  # rows looked at
    changed: int = 0  # rows that got a new version
    linked: int = 0
    suggested: int = 0
    broken: int = 0
    unusable_rules: int = 0
    unanswered: int = 0  # rows Claude could be asked about and wasn't yet
    steps: Counter[str] = field(default_factory=Counter[str])

    def counts(self) -> dict[str, int]:
        return {
            "decided": self.decided,
            "changed": self.changed,
            "linked": self.linked,
            "suggested": self.suggested,
            "broken": self.broken,
            "unusable_rules": self.unusable_rules,
            "unanswered": self.unanswered,
            **{f"step_{k}": n for k, n in sorted(self.steps.items())},
        }


@dataclass(frozen=True, slots=True)
class _Book:
    """The reference data in the shape the engines take."""

    groups: Mapping[str, str]
    category_ids: Mapping[str, UUID]
    merchants: MerchantIndex
    merchant_ids: Mapping[str, UUID]
    patterns: PatternIndex
    rules: Sequence[Rule]
    personal: Mapping[UUID, UUID]  # rules that are one person's own, with that person
    unusable_rules: int
    accounts: Mapping[UUID, AccountFacts]
    suggestions: Suggestions
    private: frozenset[str]
    refs: Mapping[UUID, str]
    closed: Closed

    def rules_for(self, account_id: UUID) -> Sequence[Rule]:
        """Someone's own rule would give itself away in an account that others see."""
        if not self.personal:
            return self.rules
        return [
            r
            for r in self.rules
            if r.rule_id not in self.personal
            or self.closed.belongs_to(account_id, self.personal[r.rule_id])
        ]

    def counts_as_hit(self, rule_id: UUID, account_id: UUID) -> bool:
        """Everyone reads a household rule's hits, so they leave closed accounts out."""
        return rule_id in self.personal or account_id not in self.closed

    def question(self, row: LedgerRow, facts: RowFacts, signals: Signals) -> Question | None:
        if row.account_id not in self.suggestions.accounts:
            return None
        return question(facts, signals, self.private)


def _book(ref: Reference) -> _Book:
    patterns = packaged_patterns()
    groups = {c.ref: c.group for c in ref.categories}
    needed = {UNCATEGORIZED, *categorize.PAIRABLE}
    needed |= {p.category for p in patterns if p.category}
    needed |= {c for c in plaid_mapping.CATEGORY_BY_PFC.values() if c}
    if missing := needed - groups.keys():
        raise ReferenceDataError(f"categories missing: {', '.join(sorted(missing))}")
    rules: list[Rule] = []
    unusable = 0
    for row in ref.rules:
        try:
            rule = parse_rule(row.rule_id, row.conditions, row.actions, row.since)
        except RuleError:
            unusable += 1
            continue
        if rule.actions.category is not None and rule.actions.category not in groups:
            unusable += 1  # its category is gone; the row falls through to the next rule
            continue
        rules.append(rule)
    return _Book(
        groups=groups,
        category_ids={c.ref: c.category_id for c in ref.categories},
        merchants=MerchantIndex(m for _, m in ref.merchants),
        merchant_ids={m.key: merchant_id for merchant_id, m in ref.merchants},
        patterns=PatternIndex(patterns),
        rules=rules,
        personal={r.rule_id: r.person_id for r in ref.rules if r.person_id is not None},
        unusable_rules=unusable,
        accounts=ref.accounts,
        suggestions=ref.suggestions,
        private=private_words(ref.suggestions.names),
        refs={c.category_id: c.ref for c in ref.categories},
        closed=ref.closed,
    )


def _wordings(row: LedgerRow) -> tuple[str, ...]:
    return tuple(dict.fromkeys(filter(None, (row.bank_description, row.description))))


def _facts(row: LedgerRow, book: _Book) -> RowFacts:
    return RowFacts(
        account_id=row.account_id,
        account_kind=book.accounts[row.account_id].kind,
        amount=row.amount,
        day=row.day,
        wordings=_wordings(row),
        provider_merchant=row.provider_merchant,
        provider_category=row.provider_category,
        provider_confidence=row.provider_confidence,
        arrived_at=row.arrived_at,
    )


def _widen(span: Span, by: timedelta) -> Span:
    start, end = span
    return (
        start - by if start - date.min > by else date.min,
        end + by if date.max - end > by else date.max,
    )


def _within(day: date | None, spans: Iterable[Span]) -> bool:
    return day is None or any(start <= day <= end for start, end in spans)


@dataclass(slots=True)
class _Links:
    partner: dict[UUID, UUID] = field(default_factory=dict[UUID, UUID])  # both directions
    outgoing: set[UUID] = field(default_factory=set[UUID])
    ambiguous: set[UUID] = field(default_factory=set[UUID])
    touched: set[UUID] = field(default_factory=set[UUID])  # rows whose links changed

    def add(self, pair: Pair) -> None:
        self.partner[pair.out_id] = pair.in_id
        self.partner[pair.in_id] = pair.out_id
        self.outgoing.add(pair.out_id)


async def _pair_up(
    store: ClassifyStore,
    rows: Mapping[UUID, LedgerRow],
    signals: Mapping[UUID, Signals],
    core: set[UUID],
    report: ClassifyReport,
    closed: Closed,
) -> _Links:
    """Link and suggest transfers around `core`, the rows that changed or are near a change.

    A possible transfer is only suggested when someone sees both sides and can answer."""
    out = _Links()
    existing = await store.links(sorted(rows))
    for link in existing:
        if link.status == "linked":
            out.add(link.pair)
    pool = [
        Leg(r.txn_id, r.account_id, r.amount, r.posted_on, signals[r.txn_id].evidence)
        for r in rows.values()
        if r.posted_on is not None and not r.edited and r.txn_id not in out.partner
    ]
    blocked = frozenset(x.pair for x in existing if x.status == "rejected")
    found = transfers.pair(pool, blocked).value

    def near(pair: Pair) -> bool:
        return pair.out_id in core or pair.in_id in core

    def answerable(pair: Pair) -> bool:
        return closed.seen_together(rows[pair.out_id].account_id, rows[pair.in_id].account_id)

    linked = [(p, score) for p, score in found.linked if near(p)]
    wanted = {p: score for p, score in found.suggested if near(p) and answerable(p)}
    had = {x.pair for x in existing if x.status == "suggested"}
    for p, _ in linked:
        out.add(p)
    stale = {p for p in had if near(p)} - wanted.keys() - {p for p, _ in linked}
    # Suggestions first: a row that is linked now must not stay in another suggestion.
    await store.drop_suggestions(sorted(stale))
    await store.add_links(linked, "linked")
    fresh = [(p, score) for p, score in sorted(wanted.items()) if p not in had]
    await store.add_links(fresh, "suggested")
    for p in (had - stale - {p for p, _ in linked}) | wanted.keys():
        out.ambiguous |= {p.out_id, p.in_id}
    for p in (*stale, *(p for p, _ in linked), *(p for p, _ in fresh)):
        out.touched |= {p.out_id, p.in_id}
    report.linked, report.suggested = len(linked), len(fresh)
    return out


def _same(current: CurrentVersion | None, new: Version) -> bool:
    if current is None:
        return False
    return (
        current.step,
        current.reason,
        current.needs_review,
        current.tags,
        current.excluded,
        current.business,
        current.category_ids,
        current.total_minor,
    ) == (
        new.step,
        new.reason,
        new.needs_review,
        new.tags,
        new.excluded,
        new.business,
        tuple(s.category_id for s in new.splits),
        sum(s.amount_minor for s in new.splits),
    )


def transfer_category(
    source: tuple[UUID, AccountFacts],
    target: tuple[UUID, AccountFacts],
    worded: str | None,
    closed: Closed,
) -> str:
    """The category of the outgoing side. What kind of account the money went to is not told to
    someone who can't see that account; the bank's own wording they see anyway."""
    if closed.hidden_from(source[0], target[0]):
        return worded if worded in categorize.PAIRABLE else TRANSFER
    return transfers.out_category(source[1], target[1], worded)


def _link_for(
    row: LedgerRow,
    signals: Signals,
    links: _Links,
    accounts: Mapping[UUID, UUID],
    book: _Book,
) -> Link:
    if row.txn_id not in links.outgoing:
        return Link(TRANSFER)
    target = accounts[links.partner[row.txn_id]]
    worded = signals.pattern.category if signals.pattern else None
    return Link(
        transfer_category(
            (row.account_id, book.accounts[row.account_id]),
            (target, book.accounts[target]),
            worded,
            book.closed,
        )
    )


def _kind(row: LedgerRow, decision: Decision) -> str:
    # Someone who typed a transaction in may have said what it was; not knowing better, keep it.
    if decision.step is Step.NONE and row.source == "manual":
        return row.kind
    return decision.kind


async def _linked_as(
    store: ClassifyStore,
    row: LedgerRow,
    signals: Signals,
    links: _Links,
    accounts: dict[UUID, UUID],
    book: _Book,
) -> Link | None:
    """The category a linked row takes; None when it is not linked."""
    partner = links.partner.get(row.txn_id)
    if partner is None:
        return None
    if partner not in accounts:
        place = await store.txn_place(partner)
        accounts[partner] = place[0] if place else row.account_id
    return _link_for(row, signals, links, accounts, book)


def _version(row: LedgerRow, result: EngineResult[categorize.Decision], book: _Book) -> Version:
    d = result.value
    # What a person added to a linked transfer stays: links never set these themselves.
    mine = row.current if row.current and row.current.step == Step.TRANSFER.value else None
    return Version(
        version=row.current.version + 1 if row.current else 1,
        author=AUTHOR,
        step=d.step.value,
        reason=d.reason,
        needs_review=d.needs_review,
        tags=tuple(sorted({*d.tags, *mine.tags})) if mine else d.tags,
        excluded=d.excluded or (mine is not None and mine.excluded),
        business=d.business or (mine is not None and mine.business),
        note=row.current.note if row.current else None,
        engine_version=result.engine_version,
        inputs_hash=result.inputs_hash,
        splits=(Split(book.category_ids[d.category], row.amount.amount_minor),),
    )


async def classify(store: ClassifyStore, span: Span | None, *, now: datetime) -> ClassifyReport:
    """Decide the rows whose day is in `span`, everything their links reach, and rows without a
    day. `None`: only broken links and rows without a day."""
    await store.lock_ledger()
    book = _book(await store.reference())
    report = ClassifyReport(unusable_rules=book.unusable_rules)
    broken = await store.break_links()
    report.broken = len(broken)
    spans = [span] if span is not None else []
    spans += [(b.day, b.day) for b in broken if b.day is not None]
    rows = {r.txn_id: r for r in await store.rows([_widen(s, MARGIN) for s in spans])}
    signals = {
        r.txn_id: categorize.read_signals(
            _facts(r, book), book.patterns, book.merchants, book.groups
        )
        for r in rows.values()
    }
    reach = [_widen(s, REACH) for s in spans]
    core = {r.txn_id for r in rows.values() if _within(r.day, reach)}
    links = await _pair_up(store, rows, signals, core, report, book.closed)
    targets = {r.txn_id for r in rows.values() if _within(r.day, spans)}
    targets |= (links.touched | {b.txn_id for b in broken}) & rows.keys()

    await store.save_merchants(
        [
            MerchantUpdate(t, m.key if m else None, m.name if m else None)
            for t in sorted(targets)
            for m in [signals[t].merchant]
        ]
    )
    # A linked partner can lie outside the rows read (linked by hand, far apart).
    accounts = {t: r.account_id for t, r in rows.items()}
    versions: list[tuple[UUID, Version]] = []
    updates: list[RowUpdate] = []
    hits: Counter[UUID] = Counter()
    for t in sorted(targets):
        row = rows[t]
        if row.edited:
            continue
        link = await _linked_as(store, row, signals[t], links, accounts, book)
        facts = _facts(row, book)
        asked = book.question(row, facts, signals[t])
        answer = book.suggestions.answers.get(asked) if asked is not None else None
        result = categorize.decide(
            facts,
            signals[t],
            book.rules_for(row.account_id),
            book.groups,
            link=link,
            ambiguous=t in links.ambiguous,
            suggestion=book.refs[answer] if answer is not None else None,
        )
        d = result.value
        report.decided += 1
        report.steps[d.step.value] += 1
        if d.step is Step.NONE and asked is not None and asked not in book.suggestions.answers:
            report.unanswered += 1
        version = _version(row, result, book)
        if not _same(row.current, version):
            versions.append((t, version))
            if d.rule_id is not None and book.counts_as_hit(d.rule_id, row.account_id):
                hits[d.rule_id] += 1
        merchant = signals[t].merchant
        system = merchant.system if merchant else None
        merchant_id = book.merchant_ids[system.key] if system else None
        update = RowUpdate(t, _kind(row, d), merchant_id)
        if (update.kind, update.merchant_id) != (row.kind, row.merchant_id):
            updates.append(update)
    await store.add_versions(versions)
    await store.update_rows(updates)
    await store.count_rule_hits(hits, now)
    report.changed = len(versions)
    return report


@dataclass(frozen=True, slots=True)
class Coverage:
    """How the household's transactions were categorized. Counts and provider codes only."""

    transactions: int
    steps: Mapping[str, int]  # `waiting`: not classified yet
    needs_review: int
    linked: int
    suggested: int
    undecided: Mapping[str, int]  # rows without a category, by reason
    askable: tuple[int, int]  # (rows, distinct merchants) Claude could be asked about
    unmapped: Mapping[str, int]  # confident provider codes without one of our categories

    def lines(self) -> list[str]:
        def pct(n: int) -> str:
            share = Decimal(100 * n) / Decimal(max(self.transactions, 1))
            return f"{n:>7}  {share.quantize(Decimal('0.1')):>5}%"

        out = [f"transactions     {self.transactions:>7}"]
        out += [f"  {step:<15}{pct(n)}" for step, n in sorted(self.steps.items())]
        out.append(f"to review        {pct(self.needs_review)}")
        if self.undecided:
            out.append("no category, by reason:")
            out += [f"  {reason:<24}{n:>6}" for reason, n in sorted(self.undecided.items())]
            rows, names = self.askable
            out.append(f"Claude could be asked about {names} merchants ({rows} transactions)")
        out.append(f"transfers linked {self.linked:>7}")
        out.append(f"transfers unsure {self.suggested:>7}")
        if self.unmapped:
            out.append("provider categories we don't map:")
            out += [f"  {code}  {n}" for code, n in sorted(self.unmapped.items())]
        return out


class CoverageStore(Protocol):
    async def step_counts(self) -> dict[str, int]: ...
    async def review_count(self) -> int: ...
    async def undecided_reasons(self) -> dict[str, int]: ...
    async def askable(self) -> tuple[int, int]: ...
    async def link_counts(self) -> dict[str, int]: ...
    async def provider_codes(self) -> list[tuple[str, str | None, int]]:
        """(code, confidence, rows) over current rows."""
        ...


async def coverage(store: CoverageStore) -> Coverage:
    steps = await store.step_counts()
    links = await store.link_counts()
    unmapped: Counter[str] = Counter()
    for code, confidence, n in await store.provider_codes():
        if (
            confidence in plaid_mapping.CONFIDENT
            and plaid_mapping.CATEGORY_BY_PFC.get(code) is None
        ):
            unmapped[code] += n
    return Coverage(
        transactions=sum(steps.values()),
        steps=steps,
        needs_review=await store.review_count(),
        linked=links.get("linked", 0),
        suggested=links.get("suggested", 0),
        undecided=await store.undecided_reasons(),
        askable=await store.askable(),
        unmapped=unmapped,
    )


def open_questions(ref: Reference, rows: Iterable[LedgerRow]) -> dict[Question, set[UUID]]:
    """What Claude could be asked now, with the accounts each question comes from. One question
    covers every row with the same description, direction and kind of account."""
    book = _book(ref)
    out: dict[Question, set[UUID]] = {}
    for row in rows:
        if row.current is None or (row.current.step, row.current.reason) != (
            Step.NONE.value,
            categorize.NO_MATCH,
        ):
            continue
        facts = _facts(row, book)
        signals = categorize.read_signals(facts, book.patterns, book.merchants, book.groups)
        asked = book.question(row, facts, signals)
        if asked is not None and asked not in book.suggestions.answers:
            out.setdefault(asked, set()).add(row.account_id)
    return out


__all__ = [
    "ClassifyReport",
    "ClassifyStore",
    "Coverage",
    "ReferenceDataError",
    "classify",
    "coverage",
    "open_questions",
]
