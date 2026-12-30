"""Ledger background jobs (docs/specs/M1.8.md §6), namespace `ledger`.

| Task | Trigger | Role |
|---|---|---|
| classify | outbox `ledger.transactions_changed`; CLI `ledger classify`; consent | dg_app |
| suggest_categories | a classification left questions, and Claude is on (M1.8 §3.5) | dg_app |

Job arguments are ids and dates, and logs hold counts only: never descriptions or amounts.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Protocol
from uuid import UUID

import procrastinate
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.ledger.application import classification, suggestions
from dollarguru.contexts.ledger.application.events import TRANSACTIONS_CHANGED
from dollarguru.contexts.ledger.infrastructure.classify_store import SqlClassifyStore
from dollarguru.contexts.ledger.infrastructure.jobs import LEDGER_QUEUE, SqlLedgerJobs
from dollarguru.contexts.platform.application.outbox import ConsumerRegistry
from dollarguru.contexts.platform.domain.outbox import OutboxEvent
from dollarguru.contexts.platform.infrastructure.jobs import SqlJobQueue, resources
from dollarguru.core.ids import HouseholdId
from dollarguru.db.session import household_scope
from dollarguru.entrypoints.ledger import ALL_DAYS, SqlSuggestWorkspace

log = logging.getLogger(__name__)

blueprint = procrastinate.Blueprint()

CONSENT = "llm_categorization"


class _Asker(suggestions.Asker, Protocol):
    @property
    def settings(self) -> suggestions.SuggestSettings: ...


_asker: _Asker | None = None


def configure(asker: _Asker | None) -> None:
    """Set the Claude client (the worker at start, or a test); None: suggestions stay off."""
    global _asker  # noqa: PLW0603 - one process-wide client, set at startup
    _asker = asker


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
        if report.unanswered and _asker is not None:
            await SqlLedgerJobs(session, SqlJobQueue(session)).suggest(UUID(household_id))
    log.info("classified %s: %s", household_id, report.counts())


@blueprint.task(
    name="suggest_categories",
    queue=LEDGER_QUEUE,
    retry=procrastinate.RetryStrategy(max_attempts=3, exponential_wait=120),
)
async def suggest_categories(household_id: str) -> None:
    if _asker is None:
        return
    res, household = resources(), UUID(household_id)
    report = await suggestions.suggest(
        SqlSuggestWorkspace(res.app_sessions),
        household,
        _asker,
        _asker.settings,
        now=res.clock.now(),
    )
    log.info("suggested for %s: %s", household_id, report.counts())
    if report.answered:
        async with household_scope(res.app_sessions, HouseholdId(household)) as session:
            await SqlLedgerJobs(session, SqlJobQueue(session)).classify(household, ALL_DAYS)


async def consent_changed(session: AsyncSession, event: OutboxEvent) -> None:
    """Agreeing brings suggestions in; withdrawing takes the ones nobody confirmed away."""
    if event.household_id is not None and event.payload.get("kind") == CONSENT:
        await SqlLedgerJobs(session, SqlJobQueue(session)).classify(event.household_id, ALL_DAYS)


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
    for change in ("ConsentGranted", "ConsentRevoked"):
        registry.register(change, f"ledger.{change}", consent_changed)
