"""Reproducible UUID v7 ids for tests. Test-only: the bits are predictable by design."""

from __future__ import annotations

import random
import uuid

from dollarguru.core.clock import Clock, epoch_millis

_MAX_MS = (1 << 48) - 1
_MAX_COUNTER = 0xFFF  # rand_a is 12 bits


class SeededIdGenerator:
    """Reproducible UUID v7s: timestamp from `clock`, random bits from `random.Random(seed)`.

    Ids from one generator are strictly increasing, even within one millisecond, because the
    12-bit `rand_a` field is used as a counter when the timestamp repeats (RFC 9562 §6.2,
    method 1).
    """

    def __init__(self, seed: int, clock: Clock) -> None:
        self._rng = random.Random(seed)  # noqa: S311 - reproducible test ids, not security
        self._clock = clock
        self._last_ms = -1
        self._counter = 0

    def new(self) -> uuid.UUID:
        ms = epoch_millis(self._clock.now())
        if not 0 <= ms <= _MAX_MS:
            raise ValueError("clock is outside the UUID v7 timestamp range")
        if ms <= self._last_ms:
            ms = self._last_ms
            self._counter += 1
            if self._counter > _MAX_COUNTER:
                ms += 1
                self._counter = 0
        else:
            self._counter = self._rng.getrandbits(11)  # leave headroom for same-ms increments
        self._last_ms = ms
        rand_b = self._rng.getrandbits(62)
        value = (ms << 80) | (0x7 << 76) | (self._counter << 64) | (0b10 << 62) | rand_b
        return uuid.UUID(int=value)
