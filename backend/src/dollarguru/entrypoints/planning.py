"""Process wiring for budgets (docs/specs/M1.9.md): joins planning, ledger and platform."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.ledger.infrastructure.spending_store import SqlSpendingStore
from dollarguru.contexts.planning.application.budgets import Desk, Reader
from dollarguru.contexts.planning.infrastructure.budget_store import SqlBudgetStore
from dollarguru.contexts.platform.infrastructure.audit_store import SqlAuditStore
from dollarguru.contexts.platform.infrastructure.fx_store import SqlFxReadStore
from dollarguru.core.clock import HOUSEHOLD_TZ_DEFAULT
from dollarguru.core.ids import SystemIdGenerator


def reader(session: AsyncSession, now: datetime) -> Reader:
    """Budgets as of today in the household's time zone; `session` is scoped to the household."""
    return Reader(
        store=SqlBudgetStore(session),
        ledger=SqlSpendingStore(session),
        fx=SqlFxReadStore(session),
        today=now.astimezone(HOUSEHOLD_TZ_DEFAULT).date(),
    )


def desk(session: AsyncSession, *, actor: str, now: datetime) -> Desk:
    return Desk(reader(session, now), SqlAuditStore(session), SystemIdGenerator(), actor, now)
