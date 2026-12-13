"""SQLAlchemy column types for money, currencies, scaled decimals and provenance.

Money is BIGINT minor units + CHAR(3) currency (ADR-004); rates and prices are NUMERIC with a
declared scale (core.decimals). Floats are refused on the way in, so a float can never reach
a money or rate column through the ORM (CLAUDE.md non-negotiable 1).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, override

from sqlalchemy import CHAR, BigInteger, Column, DateTime, Dialect, Numeric, Text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Composite, Mapped, composite, mapped_column
from sqlalchemy.types import TypeDecorator

from dollarguru.core.currency import DEFAULT_CURRENCIES, Currency, CurrencyRegistry
from dollarguru.core.decimals import Scale, ensure_fits, to_decimal
from dollarguru.core.money import Money
from dollarguru.core.provenance import Certainty, DataSource, Provenance


class CurrencyType(TypeDecorator[Currency]):
    """CHAR(3) column holding an ISO 4217 code, read back as a `Currency`."""

    impl = CHAR(3)
    cache_ok = True

    def __init__(self, registry: CurrencyRegistry = DEFAULT_CURRENCIES) -> None:
        super().__init__()
        self.registry = registry

    @override
    def process_bind_param(self, value: Currency | str | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        if isinstance(value, Currency):
            return value.code
        return self.registry.resolve(value).code

    @override
    def process_result_value(self, value: str | None, dialect: Dialect) -> Currency | None:
        return None if value is None else self.registry.resolve(value)


class ScaledDecimal(TypeDecorator[Decimal]):
    """NUMERIC(p, s) that refuses floats and values that would not fit the declared scale."""

    impl = Numeric
    cache_ok = True

    def __init__(self, scale: Scale) -> None:
        super().__init__(precision=scale.precision, scale=scale.scale, asdecimal=True)
        self.declared = scale

    @override
    def process_bind_param(self, value: Any, dialect: Dialect) -> Decimal | None:
        if value is None:
            return None
        if isinstance(value, float):
            raise TypeError("float refused for a NUMERIC column; pass Decimal, int or str")
        return ensure_fits(to_decimal(value), self.declared)


class MoneyAmount(TypeDecorator[int]):
    """BIGINT minor units. Refuses floats, bools and Decimals like `Money` does."""

    impl = BigInteger
    cache_ok = True

    @override
    def process_bind_param(self, value: Any, dialect: Dialect) -> int | None:
        if value is None:
            return None
        if type(value) is not int:
            raise TypeError(f"amount_minor must be int, got {type(value).__name__}")
        return value


def money_composite(amount_column: str, currency_column: str) -> Composite[Money]:
    """Map an (amount_minor, currency) column pair to one `Money` attribute."""
    # Plain Columns (not mapped_column) so SQLAlchemy does not re-resolve Money's dataclass
    # annotations in the mapping module's namespace.
    return composite(
        Money,
        Column(amount_column, MoneyAmount(), nullable=False),
        Column(currency_column, CurrencyType(), nullable=False),
    )


# PostgreSQL enums created by migration 0001_core; never created or altered by SQLAlchemy.
DATA_SOURCE = SAEnum(
    DataSource,
    name="data_source",
    create_type=False,
    values_callable=lambda e: [m.value for m in e],
)
CERTAINTY = SAEnum(
    Certainty, name="certainty", create_type=False, values_callable=lambda e: [m.value for m in e]
)


class ProvenanceColumns:
    """Declarative mixin: the five provenance columns of a financial fact (CLAUDE.md #5)."""

    source: Mapped[DataSource] = mapped_column(DATA_SOURCE)
    source_ref: Mapped[str | None] = mapped_column(Text)
    certainty: Mapped[Certainty] = mapped_column(CERTAINTY)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    @property
    def provenance(self) -> Provenance:
        return Provenance(
            self.source, self.source_ref, self.observed_at, self.ingested_at, self.certainty
        )
