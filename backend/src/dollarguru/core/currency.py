"""Currencies and their minor units.

A `Currency` carries its own minor-unit count, so `Money` never needs a global lookup to know
how many decimals it has. `CurrencyRegistry` turns codes (from JSON, the DB or a provider) into
`Currency` values. M0.5 builds a registry from the DB `currency` table; until then the built-in
one below is used.

Minor units come from ISO 4217 (https://www.iso.org/iso-4217-currency-codes.html, list one,
"Minor unit" column). These are a published standard, not a statutory tax number, so they live
here rather than in `rulesets/`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from dollarguru.core.errors import MoneyError, UnknownCurrencyError

_CODE = re.compile(r"[A-Z]{3}")
_MAX_MINOR_UNITS = 4  # matches CHECK (minor_units BETWEEN 0 AND 4) in docs/schema/001_core.sql


@dataclass(frozen=True, slots=True)
class Currency:
    """An ISO 4217 currency: its code and how many decimal places its minor unit has."""

    code: str
    minor_units: int

    def __post_init__(self) -> None:
        if not isinstance(self.code, str) or not _CODE.fullmatch(self.code):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise MoneyError(f"currency code must be three upper-case letters, got {self.code!r}")
        if type(self.minor_units) is not int or not 0 <= self.minor_units <= _MAX_MINOR_UNITS:
            raise MoneyError(f"minor_units must be an int in 0..4, got {self.minor_units!r}")

    def __str__(self) -> str:
        return self.code


CAD = Currency("CAD", 2)
USD = Currency("USD", 2)
EUR = Currency("EUR", 2)
GBP = Currency("GBP", 2)
JPY = Currency("JPY", 0)
CHF = Currency("CHF", 2)
AUD = Currency("AUD", 2)
MXN = Currency("MXN", 2)
INR = Currency("INR", 2)
CNY = Currency("CNY", 2)
HKD = Currency("HKD", 2)
# Three-decimal currencies exist (KWD, BHD); one is included so 3-dp handling is exercised.
KWD = Currency("KWD", 3)


class CurrencyRegistry(Mapping[str, Currency]):
    """An immutable code -> Currency lookup."""

    __slots__ = ("_by_code",)

    def __init__(self, currencies: Iterable[Currency]) -> None:
        by_code: dict[str, Currency] = {}
        for currency in currencies:
            if currency.code in by_code and by_code[currency.code] != currency:
                raise MoneyError(f"conflicting definitions for {currency.code}")
            by_code[currency.code] = currency
        self._by_code = MappingProxyType(by_code)

    def __getitem__(self, code: str) -> Currency:
        try:
            return self._by_code[code]
        except KeyError:
            raise UnknownCurrencyError(f"unknown currency {code!r}") from None

    def __iter__(self) -> Iterator[str]:
        return iter(self._by_code)

    def __len__(self) -> int:
        return len(self._by_code)

    def resolve(self, code: str) -> Currency:
        """Return the Currency for `code`, validating its format first."""
        if not _CODE.fullmatch(code):
            raise MoneyError(f"currency code must be three upper-case letters, got {code!r}")
        return self[code]


DEFAULT_CURRENCIES = CurrencyRegistry([CAD, USD, EUR, GBP, JPY, CHF, AUD, MXN, INR, CNY, HKD, KWD])
