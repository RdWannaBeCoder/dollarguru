"""In-process fixed-window rate limiter for the sign-in routes (one API replica).

Behind the `RateLimiter` port, so a shared backend (Postgres or Redis) can replace it when the
API runs as several replicas, without touching the services.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from dollarguru.contexts.identity.domain.errors import RateLimitedError

MAX_KEYS = 50_000


class InMemoryRateLimiter:
    def __init__(self, window: timedelta = timedelta(minutes=1)) -> None:
        self._window = window
        self._counts: dict[str, tuple[datetime, int]] = {}

    def hit(self, key: str, *, limit: int, now: datetime) -> None:
        start, count = self._counts.get(key, (now, 0))
        if now - start >= self._window:
            start, count = now, 0
        count += 1
        if len(self._counts) >= MAX_KEYS and key not in self._counts:
            self._evict(now)
        self._counts[key] = (start, count)
        if count > limit:
            raise RateLimitedError("too many attempts; try again shortly")

    def _evict(self, now: datetime) -> None:
        for key, (start, _) in list(self._counts.items()):
            if now - start >= self._window:
                del self._counts[key]
        if len(self._counts) >= MAX_KEYS:  # all fresh: drop the oldest half
            for key in sorted(self._counts, key=lambda k: self._counts[k][0])[: MAX_KEYS // 2]:
                del self._counts[key]
