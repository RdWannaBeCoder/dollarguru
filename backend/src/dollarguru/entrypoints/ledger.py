"""Process wiring for the ledger's person-facing services and Claude suggestions
(docs/specs/M1.8.md §3.5 to §3.8). Joins ledger, documents and platform infrastructure."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.documents.infrastructure.store import SqlDocumentStore
from dollarguru.contexts.ledger.application.desk import Desk
from dollarguru.contexts.ledger.application.suggestions import SuggestSettings
from dollarguru.contexts.ledger.infrastructure.classify_store import SqlClassifyStore
from dollarguru.contexts.ledger.infrastructure.claude_categorizer import ClaudeCategorizer
from dollarguru.contexts.ledger.infrastructure.jobs import SqlLedgerJobs
from dollarguru.contexts.ledger.infrastructure.search_store import SqlSearchStore
from dollarguru.contexts.platform.infrastructure.audit_store import SqlAuditStore
from dollarguru.contexts.platform.infrastructure.jobs import SqlJobQueue
from dollarguru.core.ids import HouseholdId, SystemIdGenerator
from dollarguru.db.engine import SessionFactory
from dollarguru.db.outbox import emit
from dollarguru.db.session import household_scope
from dollarguru.secretstore import from_env as secret_store_from_env

ALL_DAYS = (date.min, date.max)


def desk(
    session: AsyncSession, household_id: UUID, *, actor: str, now: datetime
) -> Desk[SqlSearchStore]:
    """The desk of one household transaction; `session` is already scoped to it."""

    async def send(type_: str, aggregate_id: UUID, payload: Mapping[str, object]) -> None:
        await emit(session, aggregate="txn", aggregate_id=aggregate_id, type=type_, payload=payload)

    async def reclassify() -> int | None:
        return await SqlLedgerJobs(session, SqlJobQueue(session)).classify(household_id, ALL_DAYS)

    return Desk(
        store=SqlSearchStore(session),
        audit=SqlAuditStore(session),
        emit=send,
        reclassify=reclassify,
        ids=SystemIdGenerator(),
        actor=actor,
        now=now,
    )


class _SuggestTx:
    def __init__(self, session: AsyncSession) -> None:
        self.store = SqlClassifyStore(session)
        self.usage = SqlDocumentStore(session)


@dataclass(frozen=True, slots=True)
class SqlSuggestWorkspace:
    sessions: SessionFactory
    ids: SystemIdGenerator = field(default_factory=SystemIdGenerator)

    @asynccontextmanager
    async def tx(self, household_id: UUID) -> AsyncIterator[_SuggestTx]:
        async with household_scope(self.sessions, HouseholdId(household_id)) as session:
            yield _SuggestTx(session)


def suggest_settings(env: Mapping[str, str] | None = None) -> SuggestSettings:
    """DG_LLM_CATEGORIES_MONTHLY_CAP_USD, and the household cap statement reading also uses."""
    env = os.environ if env is None else env
    base = SuggestSettings()
    own, household = (
        env.get("DG_LLM_CATEGORIES_MONTHLY_CAP_USD"),
        env.get("DG_LLM_MONTHLY_CAP_USD"),
    )
    return SuggestSettings(
        monthly_cap_micros=int(Decimal(own) * 1_000_000) if own else base.monthly_cap_micros,
        household_cap_micros=(
            int(Decimal(household) * 1_000_000) if household else base.household_cap_micros
        ),
    )


def categorizer() -> ClaudeCategorizer | None:
    """None without an Anthropic key; without a member's consent it is never asked anything."""
    store = secret_store_from_env()
    if store is None or not store.has("anthropic_api_key"):
        return None
    return ClaudeCategorizer(store.get("anthropic_api_key"), suggest_settings())
