"""Ledger background jobs (docs/specs/M1.8.md §6), namespace `ledger`.

| Task | Trigger | Role |
|---|---|---|
| classify | outbox `ledger.transactions_changed`; CLI `ledger classify` | dg_app |

Job arguments are ids and dates, and logs hold counts only: never descriptions or amounts.
"""

from __future__ import annotations

import logging
from datetime import date
from uuid import UUID

import procrastinate
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.ledger.application import classification
from dollarguru.contexts.ledger.application.events import TRANSACTIONS_CHANGED
from dollarguru.contexts.ledger.infrastructure.classify_store import SqlClassifyStore
from dollarguru.contexts.ledger.infrastructure.jobs import LEDGER_QUEUE, SqlLedgerJobs
from dollarguru.contexts.platform.application.outbox import ConsumerRegistry
from dollarguru.contexts.platform.domain.outbox import OutboxEvent
from dollarguru.contexts.platform.infrastructure.jobs import SqlJobQueue, resources
from dollarguru.core.ids import HouseholdId
from dollarguru.db.session import household_scope

log = logging.getLogger(__name__)

blueprint = procrastinate.Blueprint()

ALL_DAYS = (date.min, date.max)


@blueprint.task(
    name="classify",
    queue=LEDGER_QUEUE,
    retry=procrastinate.RetryStrategy(max_attempts=5, exponential_wait=30),
)
async def classify(household_id: str, start: str | None = None, end: str | None = None) -> None:
    res = resources()
    span = (date.fromisoformat(start), date.fromisoformat(end)) if start and end else None
    async with household_scope(res.app_sessions, HouseholdId(UUID(household_id))) as session:
        report = await classification.classify(SqlClassifyStore(session), span, now=res.clock.now())
    log.info("classified %s: %s", household_id, report.counts())


async def classify_changed(session: AsyncSession, event: OutboxEvent) -> None:
    """Queue the job rather than classify here: the dispatcher must stay quick."""
    if event.household_id is None:
        return
    first, last = event.payload.get("from"), event.payload.get("to")
    span = (
        (date.fromisoformat(first), date.fromisoformat(last))
        if isinstance(first, str) and isinstance(last, str)
        else None
    )
    await SqlLedgerJobs(session, SqlJobQueue(session)).classify(event.household_id, span)


def register(registry: ConsumerRegistry) -> None:
    registry.register(TRANSACTIONS_CHANGED, "ledger.classify", classify_changed)
