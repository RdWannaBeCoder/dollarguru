"""A household's rules: make, change, order, preview, and learn them (FR-023; M1.8 §3.4).

A rule never touches a row a person decided or a linked transfer. Without "apply to past" it
only decides rows that arrive after it. Two separate corrections of the same merchant to the
same category, and none to another, propose a rule; it does nothing until someone accepts it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.ledger.application.accounts import (
    ConflictError,
    InvalidInputError,
    NotFoundError,
)
from dollarguru.contexts.ledger.application.desk import Categories, Desk, DeskStore, log
from dollarguru.core.money import Money
from dollarguru.engines.categorize import TRANSFER, UNCATEGORIZED
from dollarguru.engines.merchant_names import words
from dollarguru.engines.rules import (
    Actions,
    Conditions,
    Rule,
    RuleError,
    RuleTarget,
    matches,
    parse_rule,
)

CORRECTIONS = 2  # separate actions before a rule is proposed (PRD FR-023)
SAMPLES = 20
MAX_RULES = 500
MAX_NAME = 80
STATUSES = frozenset({"active", "disabled", "dismissed"})
# `groups` whose categories fit one direction only; the rule then says which.
_DIRECTION = {"income": "in", "savings": "out", "debt": "out"}


@dataclass(frozen=True, slots=True)
class StoredRule:
    rule_id: UUID
    name: str | None
    priority: int
    conditions: Mapping[str, object]
    actions: Mapping[str, object]
    origin: str  # user | learned | agent_suggested
    status: str  # proposed | active | disabled | dismissed
    hits: int
    last_hit_at: datetime | None
    applies_since: datetime | None
    person_id: UUID | None = None  # one person's own (M1.12 §3.3); None: the household's


@dataclass(frozen=True, slots=True)
class RuleView:
    rule: StoredRule
    summary: str
    usable: bool  # false: its category is gone or its stored form is broken; it is skipped


@dataclass(frozen=True, slots=True)
class RuleRowFacts:
    """A current row, as a preview needs it."""

    txn_id: UUID
    account_id: UUID
    day: date | None
    amount: Money
    description: str
    bank_description: str | None
    merchant_key: str | None
    step: str | None
    linked: bool
    category_ids: tuple[UUID, ...]
    tags: tuple[str, ...]
    excluded: bool
    business: bool


@dataclass(frozen=True, slots=True)
class PreviewRow:
    row: RuleRowFacts
    changes: bool


@dataclass(frozen=True, slots=True)
class Preview:
    matches: int
    changes: int
    decided_by_you: int  # matching rows a person decided; a rule leaves them alone
    samples: tuple[PreviewRow, ...]


class RuleStore(DeskStore, Protocol):
    async def rules(self) -> list[StoredRule]:
        """Every rule but dismissed proposals, in the household's order."""
        ...

    async def rule(self, rule_id: UUID) -> StoredRule | None: ...
    async def add_rule(self, rule: StoredRule, actor: str, *, past: bool) -> None: ...
    async def update_rule(self, rule: StoredRule, *, past: bool | None) -> None:
        """`past` True: applies to every row; False: from now on; None: as it was."""
        ...

    async def set_order(self, rule_ids: Sequence[UUID]) -> None: ...
    async def rule_rows(self) -> list[RuleRowFacts]: ...
    async def account_names(self) -> Mapping[UUID, str]: ...
    async def merchant_rules(self, merchant_key: str) -> list[StoredRule]:
        """Every rule on exactly this merchant, dismissed ones included."""
        ...

    async def drop_proposals(self, rule_ids: Sequence[UUID]) -> None: ...


# The desk of edits also serves learning; its store implements RuleStore.
class _Learner(DeskStore, Protocol):
    async def add_rule(self, rule: StoredRule, actor: str, *, past: bool) -> None: ...
    async def merchant_rules(self, merchant_key: str) -> list[StoredRule]: ...
    async def drop_proposals(self, rule_ids: Sequence[UUID]) -> None: ...


def _clean_name(name: str | None) -> str | None:
    if name is None:
        return None
    cleaned = " ".join(name.split())
    if len(cleaned) > MAX_NAME:
        raise InvalidInputError(f"a rule's name has at most {MAX_NAME} characters")
    return cleaned or None


def check(
    rule_id: UUID,
    conditions: Mapping[str, object],
    actions: Mapping[str, object],
    categories: Categories,
    accounts: Mapping[UUID, str],
) -> Rule:
    """A rule someone sends must be usable now, not only well formed."""
    try:
        rule = parse_rule(rule_id, conditions, actions)
    except RuleError as exc:
        raise InvalidInputError(str(exc)) from None
    if rule.actions.category is not None:
        found = categories.by_ref.get(rule.actions.category)
        if found is None:
            raise InvalidInputError("no such category")
        categories.usable(found.category_id)
    if not rule.conditions.accounts <= accounts.keys():
        raise InvalidInputError("no such account")
    return rule


async def _owner(store: DeskStore, rule: Rule) -> UUID | None:
    """A rule that names an account not everyone sees is its maker's own."""
    closed = await store.closed()
    named = [a for a in rule.conditions.accounts if a in closed]
    if not named:
        return None
    me = await store.me()
    if not all(closed.belongs_to(a, me) for a in named):
        raise InvalidInputError("you can't make a rule for an account whose activity you can't see")
    return me


_OPS = {"contains": "contains", "starts_with": "starts with", "equals": "is"}


def _when(c: Conditions, accounts: Mapping[UUID, str], merchant: str | None) -> list[str]:
    parts: list[str] = []
    if c.merchant is not None:
        parts.append(f"merchant is {merchant or c.merchant.partition(':')[2]}")
    if c.description is not None:
        parts.append(f'description {_OPS[c.description_op or "contains"]} "{c.description}"')
    if c.direction is not None:
        parts.append("money in" if c.direction == "in" else "money out")
    if c.amount_min is not None and c.amount_max is not None:
        parts.append(f"amount from {c.amount_min} to {c.amount_max}")
    elif c.amount_min is not None:
        parts.append(f"amount at least {c.amount_min}")
    elif c.amount_max is not None:
        parts.append(f"amount at most {c.amount_max}")
    if c.accounts:
        names = sorted(accounts.get(x, "an unknown account") for x in c.accounts)
        parts.append(f"account is {' or '.join(names)}")
    if c.day_from is not None:
        parts.append(f"day of the month from {c.day_from} to {c.day_to}")
    return parts


def _then(a: Actions, categories: Categories) -> list[str]:
    parts: list[str] = []
    if a.category is not None:
        known = categories.by_ref.get(a.category)
        parts.append(f"set {known.name if known else 'a category that no longer exists'}")
    if a.transfer:
        parts.append("mark as transfer")
    if a.tags:
        parts.append(f"tag {', '.join(a.tags)}")
    if a.exclude:
        parts.append("leave out of totals")
    if a.business:
        parts.append("mark as business")
    return parts


def summarize(
    rule: Rule, categories: Categories, accounts: Mapping[UUID, str], merchant: str | None
) -> str:
    """One readable line; the app and the console show the same words."""
    when = " and ".join(_when(rule.conditions, accounts, merchant))
    return f"When {when}: {' and '.join(_then(rule.actions, categories))}"


async def summary_of(
    store: DeskStore, stored: StoredRule, categories: Categories, accounts: Mapping[UUID, str]
) -> str:
    try:
        rule = parse_rule(stored.rule_id, stored.conditions, stored.actions)
    except RuleError:
        return "This rule can no longer be read"
    key = rule.conditions.merchant
    name = await store.merchant_name(key) if key else None
    line = summarize(rule, categories, accounts, name)
    return (
        line if stored.person_id is None else f"Only for you, in accounts others can't see. {line}"
    )


async def _view(
    store: DeskStore, stored: StoredRule, categories: Categories, accounts: Mapping[UUID, str]
) -> RuleView:
    return RuleView(
        stored,
        await summary_of(store, stored, categories, accounts),
        usable=_usable(stored, categories),
    )


def _usable(stored: StoredRule, categories: Categories) -> bool:
    try:
        rule = parse_rule(stored.rule_id, stored.conditions, stored.actions)
    except RuleError:
        return False
    return rule.actions.category is None or rule.actions.category in categories.by_ref


async def listing(store: RuleStore) -> list[RuleView]:
    categories, accounts = await Categories.load(store), await store.account_names()
    return [await _view(store, r, categories, accounts) for r in await store.rules()]


async def _one(store: RuleStore, rule_id: UUID) -> RuleView:
    found = await store.rule(rule_id)
    if found is None:
        raise NotFoundError("no such rule")
    return await _view(store, found, await Categories.load(store), await store.account_names())


async def create[S: RuleStore](
    desk: Desk[S],
    name: str | None,
    conditions: Mapping[str, object],
    actions: Mapping[str, object],
    *,
    past: bool,
    personal: bool = False,
) -> RuleView:
    """New rules go on top, so the newest wish wins. `personal`: the actor's own."""
    await desk.store.lock_ledger()
    rules = await desk.store.rules()
    if len(rules) >= MAX_RULES:
        raise InvalidInputError(f"a household has at most {MAX_RULES} rules")
    rule_id = desk.ids.new()
    rule = check(
        rule_id, conditions, actions, await Categories.load(desk.store),
        await desk.store.account_names(),
    )  # fmt: skip
    owner = await desk.store.me() if personal else await _owner(desk.store, rule)
    top = min((r.priority for r in rules), default=1) - 1
    stored = StoredRule(
        rule_id,
        _clean_name(name),
        top,
        conditions,
        actions,
        "user",
        "active",
        0,
        None,
        None,
        owner,
    )
    await desk.store.add_rule(stored, desk.actor, past=past)
    detail = {"rule_id": str(rule_id), "past": past}
    await log(desk, desk.ids.new(), "create_rule", detail, target=("rule", rule_id))
    await desk.reclassify()
    return await _one(desk.store, rule_id)


@dataclass(frozen=True, slots=True)
class RulePatch:
    name: str | None = None  # "" removes it
    conditions: Mapping[str, object] | None = None
    actions: Mapping[str, object] | None = None
    status: str | None = None  # active (also accepts a proposal) | disabled | dismissed
    past: bool | None = None


async def update[S: RuleStore](desk: Desk[S], rule_id: UUID, patch: RulePatch) -> RuleView:
    await desk.store.lock_ledger()
    old = await desk.store.rule(rule_id)
    if old is None or old.status == "dismissed":
        raise NotFoundError("no such rule")
    if patch == RulePatch():
        raise InvalidInputError("nothing to change")
    status = patch.status or old.status
    if patch.status is not None:
        if patch.status not in STATUSES:
            raise InvalidInputError("status is active, disabled or dismissed")
        if patch.status == "dismissed" and old.status != "proposed":
            raise ConflictError("only a proposed rule can be dismissed; disable this one")
    conditions = old.conditions if patch.conditions is None else patch.conditions
    actions = old.actions if patch.actions is None else patch.actions
    if status == "active":
        rule = check(
            rule_id, conditions, actions, await Categories.load(desk.store),
            await desk.store.account_names(),
        )  # fmt: skip
        # Others would lose sight of a rule they all had.
        if (
            patch.conditions is not None
            and old.person_id is None
            and await _owner(desk.store, rule)
        ):
            raise InvalidInputError("not everyone sees this account; make a new rule for it")
    accepted = old.status == "proposed" and status == "active"
    priority = old.priority
    if accepted:
        priority = min((r.priority for r in await desk.store.rules()), default=1) - 1
    new = StoredRule(
        rule_id,
        _clean_name(patch.name) if patch.name is not None else old.name,
        priority,
        conditions,
        actions,
        old.origin,
        status,
        old.hits,
        old.last_hit_at,
        old.applies_since,
        old.person_id,
    )
    # An accepted proposal starts now unless its acceptance asks for the past too.
    past = bool(patch.past) if accepted else patch.past
    await desk.store.update_rule(new, past=past)
    action = {"dismissed": "dismiss_rule"}.get(status, "accept_rule" if accepted else "change_rule")
    detail: dict[str, object] = {"rule_id": str(rule_id), "status": status}
    if past is not None:
        detail["past"] = past
    await log(desk, desk.ids.new(), action, detail, target=("rule", rule_id))
    if status != "dismissed":
        await desk.reclassify()
    return await _one(desk.store, rule_id)


async def reorder[S: RuleStore](desk: Desk[S], rule_ids: Sequence[UUID]) -> list[RuleView]:
    """The complete new order of the active and disabled rules, first match first."""
    await desk.store.lock_ledger()
    have = {r.rule_id for r in await desk.store.rules() if r.status != "proposed"}
    if len(rule_ids) != len(set(rule_ids)) or set(rule_ids) != have:
        raise ConflictError("the rules changed since you loaded them; reload")
    await desk.store.set_order(rule_ids)
    detail: dict[str, object] = {"rules": len(rule_ids)}
    if rule_ids:
        await log(desk, desk.ids.new(), "order_rules", detail, target=("rule", rule_ids[0]))
        await desk.reclassify()
    return await listing(desk.store)


def _would_change(row: RuleRowFacts, rule: Rule, categories: Categories) -> bool:
    a = rule.actions
    wanted = TRANSFER if a.transfer else a.category
    category = categories.by_ref[wanted].category_id if wanted is not None else None
    return (
        (category is not None and row.category_ids != (category,))
        or not set(a.tags) <= set(row.tags)
        or (a.exclude and not row.excluded)
        or (a.business and not row.business)
    )


async def preview(
    store: RuleStore, conditions: Mapping[str, object], actions: Mapping[str, object]
) -> Preview:
    """What the rule would do to past transactions if it stood on top. Writes nothing."""
    categories = await Categories.load(store)
    rule = check(UUID(int=0), conditions, actions, categories, await store.account_names())
    owner, closed = await _owner(store, rule), await store.closed()
    found = changes = yours = 0
    samples: list[PreviewRow] = []
    for row in await store.rule_rows():
        texts = tuple(words(w) for w in (row.bank_description, row.description) if w)
        target = RuleTarget(row.merchant_key, texts, row.amount, row.account_id, row.day)
        if row.linked or not matches(rule.conditions, target):
            continue
        if owner is not None and not closed.belongs_to(row.account_id, owner):
            continue
        found += 1
        if row.step == "person":
            yours += 1
        change = row.step != "person" and _would_change(row, rule, categories)
        changes += change
        if len(samples) < SAMPLES:
            samples.append(PreviewRow(row, change))
    return Preview(found, changes, yours, tuple(samples))


# ------------------------------------------------------------------------------------ learning


async def learn[S: DeskStore](desk: Desk[S], merchant_key: str, *, personal: bool) -> UUID | None:
    """After a correction: propose a rule when the household has been consistent, and take a
    proposal back when it no longer is. Corrections in accounts others can't see are counted
    apart and propose a rule of one's own, as it names the shop (M1.12 §3.3)."""
    store: _Learner = desk.store  # type: ignore[assignment] - one SQL store serves every desk
    owner = await store.me() if personal else None
    counts = dict(await store.corrections(merchant_key, owner))
    # A household rule also acts in closed accounts; what someone has for themselves says
    # nothing about the household.
    existing = [r for r in await store.merchant_rules(merchant_key) if r.person_id in {None, owner}]
    proposals = [r for r in existing if r.status == "proposed" and r.person_id == owner]
    if len(counts) != 1:
        await store.drop_proposals([r.rule_id for r in proposals])
        return None
    [(category_id, actions)] = counts.items()
    category = (await Categories.load(store)).rows.get(category_id)
    if category is None or category.archived or category.key == UNCATEGORIZED:
        return None
    if actions < CORRECTIONS or any(
        r.status in {"active", "disabled"} or r.actions.get("set_category") == category.ref
        for r in existing
    ):
        return None
    await store.drop_proposals([r.rule_id for r in proposals])  # they were for another category
    rule_id = desk.ids.new()
    conditions: dict[str, object] = {"merchant": merchant_key}
    if category.group in _DIRECTION:
        conditions["direction"] = _DIRECTION[category.group]
    await store.add_rule(
        StoredRule(
            rule_id, None, 0, conditions, {"set_category": category.ref}, "learned", "proposed",
            0, None, None, owner,
        ),
        "system:learner",
        past=False,
    )  # fmt: skip
    return rule_id
