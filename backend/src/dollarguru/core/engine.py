"""The envelope every engine result travels in (CLAUDE.md non-negotiable 3, INV-06)."""

from __future__ import annotations

from dataclasses import dataclass

from dollarguru.core.hashing import inputs_hash


@dataclass(frozen=True, slots=True)
class EngineResult[T]:
    """An engine's output plus what is needed to reproduce it."""

    value: T
    engine_version: str
    inputs_hash: str

    @classmethod
    def of(cls, value: T, *, engine_version: str, inputs: object) -> EngineResult[T]:
        if not engine_version:
            raise ValueError("engine_version is required")
        return cls(value, engine_version, inputs_hash(inputs))
