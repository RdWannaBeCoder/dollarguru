"""SQL for budgets (docs/specs/M1.9.md §6). RLS scopes every statement to the household."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import SmallInteger, Uuid

from dollarguru.contexts.planning.application.budgets import StoredBudget, StoredVersion
from dollarguru.core.currency import Currency
from dollarguru.core.money import Money
from dollarguru.engines.budgets import (
    Carry,
    Filter,
    Line,
    PeriodType,
    Pick,
    Plan,
    PlanVersion,
    Rollover,
    Schedule,
)

_IDS = bindparam("ids", type_=ARRAY(Uuid()))
_BUDGETS = text(
    "SELECT * FROM budget WHERE :archived OR archived_at IS NULL ORDER BY created_at, id"
)
_BUDGET = text("SELECT * FROM budget WHERE id = :id")
_LOCKED = text("SELECT * FROM budget WHERE id = :id FOR NO KEY UPDATE")
_VERSIONS = text(
    "SELECT v.*, c.minor_units FROM budget_version v JOIN currency c ON c.code = v.currency "
    "WHERE v.budget_id = ANY (:ids) ORDER BY v.budget_id, v.version"
).bindparams(_IDS)
_LINES = text(
    "SELECT l.*, ARRAY(SELECT k.category_id FROM budget_line_category k "
    "WHERE k.budget_id = l.budget_id AND k.version = l.version AND k.line_id = l.line_id) "
    "AS category_ids FROM budget_line l WHERE l.budget_id = ANY (:ids) "
    "ORDER BY l.budget_id, l.version, l.position"
).bindparams(_IDS)
_PICKS = text("SELECT * FROM budget_pick WHERE budget_id = ANY (:ids)").bindparams(_IDS)
_ADD = text(
    "INSERT INTO budget (id, household_id, name, period_type, start_on, end_on, second_day, "
    "on_home, created_by, created_at) VALUES (:id, app_household(), :name, :type, :start_on, "
    ":end_on, :second_day, :on_home, :by, :at)"
)
_ADD_VERSION = text(
    "INSERT INTO budget_version (budget_id, version, household_id, applies_from, only_period, "
    "total_minor, currency, filter, thresholds, rest_rollover, rest_cap_minor, author, "
    "created_at) VALUES (:id, :version, app_household(), :applies_from, :only, :total, "
    ":currency, CAST(:filter AS jsonb), :thresholds, :rollover, :cap, :by, :at)"
).bindparams(bindparam("thresholds", type_=ARRAY(SmallInteger())))
_ADD_LINE = text(
    "INSERT INTO budget_line (budget_id, version, line_id, household_id, position, name, "
    "planned_minor, rollover, cap_minor) VALUES (:id, :version, :line, app_household(), "
    ":position, :name, :planned, :rollover, :cap)"
)
_ADD_CATEGORY = text(
    "INSERT INTO budget_line_category (budget_id, version, category_id, line_id, household_id) "
    "VALUES (:id, :version, :category, :line, app_household())"
)
_CLEAR_HOME = text("UPDATE budget SET on_home = false WHERE on_home")
_UPDATE = text(
    "UPDATE budget SET name = :name, on_home = :on_home, archived_at = :archived_at WHERE id = :id"
)
_SET_PICK = text(
    "INSERT INTO budget_pick (budget_id, txn_id, household_id, included, count_on, author, "
    "created_at) VALUES (:id, :txn, app_household(), :included, :count_on, :by, :at) "
    "ON CONFLICT (budget_id, txn_id) DO UPDATE SET included = EXCLUDED.included, "
    "count_on = EXCLUDED.count_on, author = EXCLUDED.author, created_at = EXCLUDED.created_at"
)
_DROP_PICKS = text("DELETE FROM budget_pick WHERE budget_id = :id AND txn_id = ANY (:ids)")


def _filter_json(flt: Filter) -> str:
    return json.dumps(
        {
            "account_ids": sorted(str(a) for a in flt.account_ids),
            "tags": sorted(flt.tags),
            "merchant_keys": sorted(flt.merchant_keys),
            "without_tags": sorted(flt.without_tags),
            "business": flt.business,
            "by_hand": flt.by_hand,
        }
    )


def _filter(stored: dict[str, Any]) -> Filter:
    return Filter(
        account_ids=frozenset(UUID(a) for a in stored.get("account_ids", ())),
        tags=frozenset(stored.get("tags", ())),
        merchant_keys=frozenset(stored.get("merchant_keys", ())),
        without_tags=frozenset(stored.get("without_tags", ())),
        business=bool(stored.get("business")),
        by_hand=bool(stored.get("by_hand")),
    )


def _carry(rollover: str, cap: int | None, currency: Currency) -> Carry:
    return Carry(Rollover(rollover), None if cap is None else Money(cap, currency))


def _version(r: Any, lines: Sequence[Any]) -> StoredVersion:
    currency = Currency(r.currency, r.minor_units)
    plan = Plan(
        Money(r.total_minor, currency),
        tuple(
            Line(
                x.line_id,
                frozenset(x.category_ids),
                Money(x.planned_minor, currency),
                _carry(x.rollover, x.cap_minor, currency),
            )
            for x in lines
        ),
        _filter(r.filter),
        tuple(r.thresholds),
        _carry(r.rest_rollover, r.rest_cap_minor, currency),
    )
    return StoredVersion(
        PlanVersion(r.version, r.applies_from, r.only_period, plan),
        {x.line_id: x.name for x in lines},
        r.author,
        r.created_at,
    )


class SqlBudgetStore:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def _full(self, rows: Sequence[Any]) -> list[StoredBudget]:
        ids = {"ids": [r.id for r in rows]}
        if not rows:
            return []
        lines: defaultdict[tuple[UUID, int], list[Any]] = defaultdict(list)
        for x in (await self._s.execute(_LINES, ids)).all():
            lines[(x.budget_id, x.version)].append(x)
        versions: defaultdict[UUID, list[StoredVersion]] = defaultdict(list)
        for v in (await self._s.execute(_VERSIONS, ids)).all():
            versions[v.budget_id].append(_version(v, lines[(v.budget_id, v.version)]))
        picks: defaultdict[UUID, dict[UUID, Pick]] = defaultdict(dict)
        for p in (await self._s.execute(_PICKS, ids)).all():
            picks[p.budget_id][p.txn_id] = Pick(p.included, p.count_on)
        return [
            StoredBudget(
                budget_id=r.id,
                name=r.name,
                schedule=Schedule(PeriodType(r.period_type), r.start_on, r.end_on, r.second_day),
                on_home=r.on_home,
                archived=r.archived_at is not None,
                versions=tuple(versions[r.id]),
                picks=picks[r.id],
            )
            for r in rows
        ]

    async def budgets(self, *, archived: bool) -> list[StoredBudget]:
        return await self._full((await self._s.execute(_BUDGETS, {"archived": archived})).all())

    async def budget(self, budget_id: UUID, *, lock: bool = False) -> StoredBudget | None:
        rows = (await self._s.execute(_LOCKED if lock else _BUDGET, {"id": budget_id})).all()
        return next(iter(await self._full(rows)), None)

    async def add(self, budget: StoredBudget, actor: str, at: datetime) -> None:
        s = budget.schedule
        await self._s.execute(
            _ADD,
            {
                "id": budget.budget_id,
                "name": budget.name,
                "type": s.type.value,
                "start_on": s.start_on,
                "end_on": s.end_on,
                "second_day": s.second_day,
                "on_home": budget.on_home,
                "by": actor,
                "at": at,
            },
        )
        for version in budget.versions:
            await self.add_version(budget.budget_id, version)

    async def add_version(self, budget_id: UUID, version: StoredVersion) -> None:
        v, plan = version.plan, version.plan.plan
        key = {"id": budget_id, "version": v.version}
        await self._s.execute(
            _ADD_VERSION,
            {
                **key,
                "applies_from": v.applies_from,
                "only": v.only,
                "total": plan.total.amount_minor,
                "currency": plan.total.currency.code,
                "filter": _filter_json(plan.filter),
                "thresholds": list(plan.thresholds),
                "rollover": plan.rest.rollover.value,
                "cap": plan.rest.cap.amount_minor if plan.rest.cap is not None else None,
                "by": version.author,
                "at": version.at,
            },
        )
        lines = [
            {
                **key,
                "line": x.line_id,
                "position": n,
                "name": version.names.get(x.line_id),
                "planned": x.planned.amount_minor,
                "rollover": x.carry.rollover.value,
                "cap": x.carry.cap.amount_minor if x.carry.cap is not None else None,
            }
            for n, x in enumerate(plan.lines)
        ]
        if lines:
            await self._s.execute(_ADD_LINE, lines)
            await self._s.execute(
                _ADD_CATEGORY,
                [
                    {**key, "line": x.line_id, "category": c}
                    for x in plan.lines
                    for c in sorted(x.category_ids)
                ],
            )

    async def clear_home(self) -> None:
        await self._s.execute(_CLEAR_HOME)

    async def update(
        self, budget_id: UUID, *, name: str, on_home: bool, archived_at: datetime | None
    ) -> None:
        await self._s.execute(
            _UPDATE,
            {"id": budget_id, "name": name, "on_home": on_home, "archived_at": archived_at},
        )

    async def set_pick(
        self, budget_id: UUID, txn_id: UUID, pick: Pick, actor: str, at: datetime
    ) -> None:
        await self._s.execute(
            _SET_PICK,
            {
                "id": budget_id,
                "txn": txn_id,
                "included": pick.included,
                "count_on": pick.count_on,
                "by": actor,
                "at": at,
            },
        )

    async def drop_picks(self, budget_id: UUID, txn_ids: Sequence[UUID]) -> None:
        if txn_ids:
            await self._s.execute(
                _DROP_PICKS.bindparams(_IDS), {"id": budget_id, "ids": list(txn_ids)}
            )
