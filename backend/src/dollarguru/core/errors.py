"""Domain error hierarchy for core primitives.

Errors carry enough context to debug, but never account numbers, tokens or document text
(CLAUDE.md non-negotiable 7).
"""

from __future__ import annotations


class DomainError(ValueError):
    """Base class for every rule a domain value refuses to break.

    It subclasses ValueError so Pydantic reports these as validation errors (HTTP 422 later).
    """


class NaiveDatetimeError(DomainError):
    """A datetime without a time zone was given where an instant is required."""


class MoneyError(DomainError):
    """A Money value or operation is invalid."""


class CurrencyMismatchError(MoneyError):
    """Two amounts in different currencies were combined without an explicit FxRate."""


class PrecisionError(MoneyError):
    """A value has more decimal places than its declared scale allows and no rounding was named."""


class MoneyOverflowError(MoneyError):
    """An amount does not fit PostgreSQL BIGINT, the column type every amount is stored in."""


class UnknownCurrencyError(MoneyError):
    """The currency code is well-formed but not in the registry in use."""


class FxError(DomainError):
    """An FX rate or conversion is invalid."""


class FxDateMismatchError(FxError):
    """Two FX legs with different dates were combined into a cross rate."""


class ProvenanceError(DomainError):
    """Provenance metadata is missing or malformed."""
