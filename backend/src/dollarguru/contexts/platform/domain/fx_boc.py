"""Parse Bank of Canada Valet daily exchange rates (docs/specs/M0.5.md §4.3).

`GET /valet/observations/group/FX_RATES_DAILY/json` returns, besides metadata:

    {"observations": [{"d": "2026-12-11", "FXUSDCAD": {"v": "1.3712"}, ...}, ...]}

Series `FXxxxCAD` is the CAD price of one unit of `xxx`. The Bank publishes once per business
day, usually with 4 decimals (up to 6); weekends and holidays have no observation. Values are
indicative rates, not transaction rates.

The JSON must be decoded with `parse_float=Decimal` so no rate ever passes through a float
(CLAUDE.md #1). This module is pure: no I/O, no clock.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from dollarguru.core.errors import FxError

SERIES = re.compile(r"^FX([A-Z]{3})CAD$")
SOURCE_REF_PREFIX = "boc_valet:"
MAX_SCALE = 10  # fx_rate.rate is NUMERIC(18,10)
MAX_INTEGER_DIGITS = 8


class ValetFormatError(FxError):
    """The Valet response is not in the expected shape."""


@dataclass(frozen=True, slots=True)
class Observation:
    """1 `base` = `rate` CAD on `as_of`, from series `series`."""

    base: str
    as_of: date
    rate: Decimal
    series: str

    @property
    def source_ref(self) -> str:
        return SOURCE_REF_PREFIX + self.series


@dataclass(frozen=True, slots=True)
class ParseResult:
    observations: tuple[Observation, ...]
    skipped_series: frozenset[str] = field(default_factory=frozenset[str])  # not in `known`
    rejected: tuple[str, ...] = ()  # "<series> <date>: reason"


def _rate(raw: object, where: str) -> Decimal:
    if isinstance(raw, float):
        raise ValetFormatError(f"{where}: rate decoded as float; decode with parse_float=Decimal")
    if isinstance(raw, Decimal):
        value = raw
    elif isinstance(raw, str):
        try:
            value = Decimal(raw)
        except ArithmeticError as exc:
            raise ValueError(f"{where}: not a number {raw!r}") from exc
    else:
        raise ValueError(f"{where}: not a number {raw!r}")
    if not value.is_finite() or value <= 0:
        raise ValueError(f"{where}: rate must be positive, got {raw!r}")
    exponent = value.as_tuple().exponent
    scale = -exponent if isinstance(exponent, int) and exponent < 0 else 0
    if scale > MAX_SCALE:
        raise ValueError(f"{where}: {scale} decimals exceed NUMERIC(18,10)")
    if value.adjusted() >= MAX_INTEGER_DIGITS:
        raise ValueError(f"{where}: {raw!r} is too large for NUMERIC(18,10)")
    return value


def parse_observations(payload: object, known: Iterable[str]) -> ParseResult:
    """Turn a decoded Valet payload into observations for the `known` currency codes.

    Series for unknown currencies are skipped and reported. A malformed value rejects that one
    observation (reported) without losing the rest; a malformed document raises.
    """
    if not isinstance(payload, Mapping):
        raise ValetFormatError("Valet response is not a JSON object")
    raw_obs = payload.get("observations")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if not isinstance(raw_obs, list):
        raise ValetFormatError("Valet response has no observations list")
    known_codes = frozenset(known)
    out: list[Observation] = []
    skipped: set[str] = set()
    rejected: list[str] = []
    for item in raw_obs:  # pyright: ignore[reportUnknownVariableType]
        if not isinstance(item, Mapping) or not isinstance(item.get("d"), str):  # pyright: ignore[reportUnknownMemberType]
            raise ValetFormatError("an observation has no date")
        try:
            day = date.fromisoformat(item["d"])  # pyright: ignore[reportUnknownArgumentType]
        except ValueError as exc:
            raise ValetFormatError(f"bad observation date {item['d']!r}") from exc
        for key, cell in item.items():  # pyright: ignore[reportUnknownVariableType]
            m = SERIES.fullmatch(str(key))  # pyright: ignore[reportUnknownArgumentType]
            if m is None:
                continue
            code = m.group(1)
            if code not in known_codes:
                skipped.add(str(key))  # pyright: ignore[reportUnknownArgumentType]
                continue
            where = f"{key} {day.isoformat()}"
            # The Bank leaves a cell empty (or omits "v") when a rate is not available.
            value = cell.get("v") if isinstance(cell, Mapping) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if value is None or value == "":
                continue
            try:
                rate = _rate(value, where)
            except ValetFormatError:
                raise
            except ValueError as exc:
                rejected.append(str(exc))
                continue
            out.append(Observation(code, day, rate, str(key)))  # pyright: ignore[reportUnknownArgumentType]
    out.sort(key=lambda o: (o.as_of, o.base))
    return ParseResult(tuple(out), frozenset(skipped), tuple(rejected))
