"""Reading an unknown statement PDF with Claude (docs/specs/M1.2.md §3.8).

Three steps, so the slow network call never holds a database transaction open:

    await check_budget(store, settings, now)       # in a household transaction
    answer = await reader.read(pdf)                # no transaction
    outcome = await record(store, ids, settings, document_id, answer)   # in a transaction

The person's per-file consent is checked by the caller before step 1. Every call is recorded in
`llm_usage` (tokens and cost, never content), and a household's monthly spend is capped.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.documents.application.ports import (
    DocumentStore,
    ReaderAnswer,
    StatementReader,
    Usage,
)
from dollarguru.contexts.documents.domain.statement_draft import (
    PURPOSE,
    SCHEMA,
    SYSTEM_PROMPT,
    USER_PROMPT,
    DraftAccount,
    DraftError,
    DraftRow,
    Price,
    StatementDraft,
    cost_micros,
    missing_from_text,
    parse_draft,
    text_amounts,
)

__all__ = [
    "DEFAULT_PRICES",
    "SCHEMA",
    "SYSTEM_PROMPT",
    "USER_PROMPT",
    "BudgetExhausted",
    "DraftAccount",
    "DraftRow",
    "LlmOutcome",
    "LlmSettings",
    "Price",
    "StatementDraft",
    "StatementReader",
    "check_budget",
    "cost_micros",
    "missing_from_text",
    "month_start",
    "record",
    "text_amounts",
]

# US$ per million tokens (platform.claude.com pricing, checked 2026-12-20). A server-side
# fallback can answer on another model; each is priced at its own rate.
DEFAULT_PRICES: Mapping[str, Price] = {
    "claude-opus-5-5": Price(input_micros=4, output_micros=20),
    "claude-opus-5": Price(input_micros=5, output_micros=25),
    "claude-opus-4-8": Price(input_micros=5, output_micros=25),
    "claude-sonnet-5-5": Price(input_micros=2, output_micros=10),
}
DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_CAP_MICROS = 5_000_000  # US$5 per household per calendar month (Q4)


@dataclass(frozen=True, slots=True)
class LlmSettings:
    model: str = DEFAULT_MODEL
    effort: str = "medium"
    monthly_cap_micros: int = DEFAULT_CAP_MICROS
    max_tokens: int = 32_000
    prices: Mapping[str, Price] = field(default_factory=lambda: dict(DEFAULT_PRICES))


class BudgetExhausted(Exception):  # noqa: N818 - reads as a state, like the API error code
    """The household's Claude spend this month has reached the cap."""

    code = "cap_reached"


class Ids(Protocol):
    def new(self) -> UUID: ...


def month_start(now: datetime) -> datetime:
    utc = now.astimezone(UTC)
    return datetime(utc.year, utc.month, 1, tzinfo=UTC)


async def check_budget(store: DocumentStore, settings: LlmSettings, now: datetime) -> int:
    """Remaining US$ millionths this month; raises BudgetExhausted at or over the cap."""
    spent = await store.spent_since(month_start(now))
    if spent >= settings.monthly_cap_micros:
        raise BudgetExhausted
    return settings.monthly_cap_micros - spent


@dataclass(frozen=True, slots=True)
class LlmOutcome:
    usage_id: UUID
    model: str
    cost_micros: int
    draft: StatementDraft | None
    error_code: str | None  # llm_declined | llm_incomplete | llm_<schema problem> | unreadable


async def record(
    store: DocumentStore,
    ids: Ids,
    settings: LlmSettings,
    document_id: UUID,
    answer: ReaderAnswer,
) -> LlmOutcome:
    cost = cost_micros(settings.prices, answer.model, answer.input_tokens, answer.output_tokens)
    usage = Usage(
        usage_id=ids.new(),
        purpose=PURPOSE,
        model=answer.model,
        input_tokens=answer.input_tokens,
        output_tokens=answer.output_tokens,
        cost_micros=cost,
        document_id=document_id,
    )
    await store.add_usage(usage)
    draft: StatementDraft | None = None
    error: str | None = None
    if answer.data is None:
        error = "llm_declined" if answer.stop_reason == "refusal" else "llm_incomplete"
    else:
        try:
            draft = parse_draft(answer.data)
        except DraftError as exc:
            error = f"llm_{exc.code}"
        else:
            if draft.unreadable or not draft.rows:
                error, draft = "unreadable", None
    return LlmOutcome(usage.usage_id, answer.model, cost, draft, error)
