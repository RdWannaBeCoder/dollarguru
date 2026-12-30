"""A household's own categorization rules (FR-023; docs/specs/M1.8.md §3.4).

Pure. Rules are tried in the household's order and the first one that matches wins. Conditions
are plain comparisons, never regular expressions, so no rule can stall the worker. All of a
rule's conditions must hold.

Stored form (`rule.conditions`, `rule.actions`, JSON):

    conditions: {"merchant": "sys:tim_hortons",
                 "description": {"op": "contains", "value": "PARKING"},
                 "direction": "out",
                 "amount": {"min": "10.00", "max": "50.00"},      # sizes, never negative
                 "accounts": ["<uuid>"],
                 "day_of_month": {"from": 28, "to": 3}}           # may wrap the month end
    actions:    {"set_category": "coffee", "add_tags": ["work"], "transfer": true,
                 "exclude": true, "business": true}

`set_category` is a system category key or the id of one of the household's own categories.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import cast
from uuid import UUID

from dollarguru.core.money import Money
from dollarguru.engines.merchant_names import words

ENGINE_VERSION = "rules/2"
OPS = frozenset({"contains", "starts_with", "equals"})
DIRECTIONS = frozenset({"in", "out"})
LAST_DAY = 31

_CONDITIONS = frozenset(
    {"merchant", "description", "direction", "amount", "accounts", "day_of_month"}
)
# `apply_to_past` belongs to the request that saved the rule, not to matching.
_ACTIONS = frozenset(
    {"set_category", "add_tags", "transfer", "exclude", "business", "apply_to_past"}
)


class RuleError(ValueError):
    """The stored or submitted rule is not usable."""


@dataclass(frozen=True, slots=True)
class Conditions:
    merchant: str | None = None
    description_op: str | None = None
    description: str | None = None  # in `words` form
    direction: str | None = None
    amount_min: Decimal | None = None
    amount_max: Decimal | None = None
    accounts: frozenset[UUID] = frozenset()
    day_from: int | None = None
    day_to: int | None = None


@dataclass(frozen=True, slots=True)
class Actions:
    category: str | None = None
    tags: tuple[str, ...] = ()
    transfer: bool = False
    exclude: bool = False
    business: bool = False


@dataclass(frozen=True, slots=True)
class Rule:
    rule_id: UUID
    conditions: Conditions
    actions: Actions
    # Set when the person did not ask for the past: only rows that arrived since then match.
    since: datetime | None = None


@dataclass(frozen=True, slots=True)
class RuleTarget:
    """The facts a rule can look at."""

    merchant_key: str | None
    wordings: tuple[str, ...]  # every description we have for the row, in `words` form
    amount: Money
    account_id: UUID
    day: date | None  # None while pending without a date
    arrived_at: datetime | None = None  # when the household first had the row


def _object(value: object, what: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise RuleError(f"{what} must be an object")
    return cast(Mapping[str, object], value)


def _known(value: Mapping[str, object], allowed: frozenset[str], what: str) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise RuleError(f"unknown {what}: {', '.join(unknown)}")


def _text(value: object, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RuleError(f"{what} must be text")
    return value.strip()


def _items(value: object, what: str) -> Sequence[object]:
    if not isinstance(value, list | tuple) or not value:
        raise RuleError(f"{what} must be a list with at least one entry")
    return cast(Sequence[object], value)


def _flag(value: object, what: str) -> bool:
    if not isinstance(value, bool):
        raise RuleError(f"{what} must be true or false")
    return value


def _amount(value: object, what: str) -> Decimal | None:
    if value is None:
        return None
    try:
        amount = Decimal(_text(value, what))
    except InvalidOperation as exc:
        raise RuleError(f"{what} must be a decimal string") from exc
    if not amount.is_finite() or amount < 0:
        raise RuleError(f"{what} must be zero or more")
    return amount


def _day(value: object, what: str) -> int:
    if type(value) is not int or not 1 <= value <= LAST_DAY:
        raise RuleError(f"{what} must be a day from 1 to {LAST_DAY}")
    return value


def _choice(value: object, allowed: frozenset[str], what: str) -> str:
    text = _text(value, what)
    if text not in allowed:
        raise RuleError(f"{what} must be one of {', '.join(sorted(allowed))}")
    return text


def _parse_conditions(raw: Mapping[str, object]) -> Conditions:
    _known(raw, _CONDITIONS, "condition")
    if not raw:
        raise RuleError("a rule needs at least one condition")
    op = description = None
    if "description" in raw:
        d = _object(raw["description"], "description")
        _known(d, frozenset({"op", "value"}), "description field")
        op = _choice(d.get("op"), OPS, "description op")
        description = words(_text(d.get("value"), "description value"))
        if not description:
            raise RuleError("description value needs a letter or a digit")
    low = high = None
    if "amount" in raw:
        a = _object(raw["amount"], "amount")
        _known(a, frozenset({"min", "max"}), "amount field")
        low, high = _amount(a.get("min"), "amount min"), _amount(a.get("max"), "amount max")
        if low is None and high is None:
            raise RuleError("an amount range needs a min or a max")
        if low is not None and high is not None and low > high:
            raise RuleError("amount min is above max")
    day_from = day_to = None
    if "day_of_month" in raw:
        r = _object(raw["day_of_month"], "day_of_month")
        _known(r, frozenset({"from", "to"}), "day_of_month field")
        day_from, day_to = _day(r.get("from"), "day from"), _day(r.get("to"), "day to")
    accounts: frozenset[UUID] = frozenset()
    if "accounts" in raw:
        try:
            accounts = frozenset(
                UUID(_text(a, "account")) for a in _items(raw["accounts"], "accounts")
            )
        except RuleError:
            raise
        except ValueError as exc:
            raise RuleError("accounts must be account ids") from exc
    return Conditions(
        merchant=_text(raw["merchant"], "merchant") if "merchant" in raw else None,
        description_op=op,
        description=description,
        direction=_choice(raw["direction"], DIRECTIONS, "direction")
        if "direction" in raw
        else None,
        amount_min=low,
        amount_max=high,
        accounts=accounts,
        day_from=day_from,
        day_to=day_to,
    )


def _parse_actions(raw: Mapping[str, object]) -> Actions:
    _known(raw, _ACTIONS, "action")
    tags: tuple[str, ...] = ()
    if "add_tags" in raw:
        tags = tuple(sorted({_text(t, "tag") for t in _items(raw["add_tags"], "add_tags")}))
    actions = Actions(
        category=_text(raw["set_category"], "set_category") if "set_category" in raw else None,
        tags=tags,
        transfer=_flag(raw.get("transfer", False), "transfer"),
        exclude=_flag(raw.get("exclude", False), "exclude"),
        business=_flag(raw.get("business", False), "business"),
    )
    if actions == Actions():
        raise RuleError("a rule needs at least one action")
    if actions.transfer and actions.category is not None:
        raise RuleError("a rule sets a category or marks a transfer, not both")
    return actions


def parse_rule(
    rule_id: UUID, conditions: object, actions: object, since: datetime | None = None
) -> Rule:
    """Validate the stored JSON; raises `RuleError` with a message a person can act on."""
    return Rule(
        rule_id,
        _parse_conditions(_object(conditions, "conditions")),
        _parse_actions(_object(actions, "actions")),
        since,
    )


def _description_matches(c: Conditions, wordings: Iterable[str]) -> bool:
    value = c.description
    if value is None:
        return True
    if c.description_op == "equals":
        return any(w == value for w in wordings)
    if c.description_op == "starts_with":
        return any(w.startswith(value) for w in wordings)
    return any(value in w for w in wordings)


def _day_matches(c: Conditions, day: date | None) -> bool:
    if c.day_from is None or c.day_to is None:
        return True
    if day is None:
        return False
    if c.day_from <= c.day_to:
        return c.day_from <= day.day <= c.day_to
    return day.day >= c.day_from or day.day <= c.day_to


def matches(c: Conditions, t: RuleTarget) -> bool:
    size = abs(t.amount.to_decimal())
    direction = "out" if t.amount.is_negative() else "in"
    return (
        (c.merchant is None or c.merchant == t.merchant_key)
        and (c.direction is None or c.direction == direction)
        and (c.amount_min is None or size >= c.amount_min)
        and (c.amount_max is None or size <= c.amount_max)
        and (not c.accounts or t.account_id in c.accounts)
        and _day_matches(c, t.day)
        and _description_matches(c, t.wordings)
    )


def _in_force(rule: Rule, target: RuleTarget) -> bool:
    return rule.since is None or (target.arrived_at is not None and target.arrived_at >= rule.since)


def first_match(rules: Sequence[Rule], target: RuleTarget) -> Rule | None:
    """The first rule in the household's order whose conditions all hold."""
    return next((r for r in rules if _in_force(r, target) and matches(r.conditions, target)), None)
