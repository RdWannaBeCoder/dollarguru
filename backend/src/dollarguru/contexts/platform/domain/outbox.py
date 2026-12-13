"""Outbox events as consumers see them (ADR-005)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True, slots=True)
class OutboxEvent:
    id: int
    household_id: UUID | None
    aggregate: str
    aggregate_id: UUID | None
    type: str
    payload: Mapping[str, object]
    created_at: datetime


def retry_delay_seconds(attempts: int) -> int:
    """Exponential backoff after `attempts` failures: 2, 4, 8 … capped at one hour."""
    return min(2 ** max(attempts, 1), 3600)
