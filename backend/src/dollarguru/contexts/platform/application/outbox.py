"""Outbox consumer registry (ADR-005).

A consumer is an async handler for one event type, run by the dispatcher in its own
transaction, inside the event's household scope. Delivery is at-least-once across crashes of
side effects outside the database, so handlers must be idempotent; database-only handlers are
effectively exactly-once because the delivery record commits in the same transaction.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.domain.outbox import OutboxEvent

type Handler = Callable[[AsyncSession, OutboxEvent], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class Consumer:
    name: str
    event_type: str
    handler: Handler


class ConsumerRegistry:
    def __init__(self) -> None:
        self._by_type: dict[str, list[Consumer]] = {}
        self._names: set[str] = set()

    def register(self, event_type: str, name: str, handler: Handler) -> None:
        if name in self._names:
            raise ValueError(f"consumer {name!r} is already registered")
        self._names.add(name)
        self._by_type.setdefault(event_type, []).append(Consumer(name, event_type, handler))

    def consumer(self, event_type: str, *, name: str) -> Callable[[Handler], Handler]:
        """Decorator form of `register`."""

        def wrap(handler: Handler) -> Handler:
            self.register(event_type, name, handler)
            return handler

        return wrap

    def for_type(self, event_type: str) -> list[Consumer]:
        return list(self._by_type.get(event_type, ()))
