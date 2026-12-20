"""Which date format does a statement file use? (FR-006 "date-format detection", M1.2 §3.3)

Pure. Bank exports write dates many ways, and `03/04/2026` is March 4 in one bank's file and
April 3 in another's. `detect` keeps every format that reads *all* of the values into a plausible
window: not after `as_of` (plus one day for time zones) and not more than 15 years before it.
One survivor is used. Several survivors (a file whose days are all 12 or less) are returned so
the caller asks the person; the engine never guesses.

Month names are parsed from a fixed English table rather than `strptime("%b")`, which depends
on the process locale.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from dollarguru.core.engine import EngineResult

ENGINE_VERSION = "date_formats/1"

# Statements older than this are not plausible imports (CRA keeps 6 years; 15 leaves room for
# old mortgage or RESP history without accepting a misread century).
MAX_AGE = timedelta(days=15 * 366)
FUTURE_SLACK = timedelta(days=1)  # a statement dated "today" in another time zone

_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
    )
}
_MONTHS["sept"] = 9
_MONTHS.update(
    {
        name: i + 1
        for i, name in enumerate(
            (
                "january",
                "february",
                "march",
                "april",
                "may",
                "june",
                "july",
                "august",
                "september",
                "october",
                "november",
                "december",
            )
        )
    }
)

_TWO_DIGIT_PIVOT = 70  # yy < 70 → 20yy, else 19yy (statements are never from the 1960s)


def _year(text: str) -> int:
    y = int(text)
    if len(text) == 2:  # noqa: PLR2004 - two-digit year
        return 2000 + y if y < _TWO_DIGIT_PIVOT else 1900 + y
    return y


def _month(text: str) -> int:
    key = text.casefold().rstrip(".")
    if key not in _MONTHS:
        raise ValueError(f"unknown month {text!r}")
    return _MONTHS[key]


type _Reader = Callable[[re.Match[str]], date]


@dataclass(frozen=True, slots=True)
class DateFormat:
    code: str  # stable id stored on the import (e.g. "MM/DD/YYYY")
    pattern: re.Pattern[str]
    reader: _Reader

    def parse(self, value: str) -> date:
        m = self.pattern.fullmatch(value.strip())
        if m is None:
            raise ValueError(f"{value!r} does not match {self.code}")
        return self.reader(m)


def _ymd(m: re.Match[str]) -> date:
    return date(_year(m["y"]), int(m["m"]), int(m["d"]))


def _ymd_named(m: re.Match[str]) -> date:
    return date(_year(m["y"]), _month(m["m"]), int(m["d"]))


_NUM_MDY = re.compile(r"(?P<m>\d{1,2})[/.-](?P<d>\d{1,2})[/.-](?P<y>\d{4}|\d{2})")
_NUM_DMY = re.compile(r"(?P<d>\d{1,2})[/.-](?P<m>\d{1,2})[/.-](?P<y>\d{4}|\d{2})")

FORMATS: tuple[DateFormat, ...] = (
    DateFormat("YYYY-MM-DD", re.compile(r"(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})"), _ymd),
    DateFormat("YYYY/MM/DD", re.compile(r"(?P<y>\d{4})/(?P<m>\d{1,2})/(?P<d>\d{1,2})"), _ymd),
    DateFormat("YYYYMMDD", re.compile(r"(?P<y>\d{4})(?P<m>\d{2})(?P<d>\d{2})"), _ymd),
    DateFormat("MM/DD/YYYY", _NUM_MDY, _ymd),
    DateFormat("DD/MM/YYYY", _NUM_DMY, _ymd),
    DateFormat(
        "DD-Mon-YYYY",
        re.compile(r"(?P<d>\d{1,2})[ -](?P<m>[A-Za-z]{3,9}\.?)[ -](?P<y>\d{4}|\d{2})"),
        _ymd_named,
    ),
    DateFormat(
        "Mon DD, YYYY",
        re.compile(r"(?P<m>[A-Za-z]{3,9}\.?) (?P<d>\d{1,2}),? (?P<y>\d{4})"),
        _ymd_named,
    ),
)
BY_CODE = {f.code: f for f in FORMATS}


def parse(value: str, code: str) -> date:
    """Read one value with a known format code. Raises ValueError (or KeyError for a bad code)."""
    return BY_CODE[code].parse(value)


def _reads_all(fmt: DateFormat, values: Sequence[str], earliest: date, latest: date) -> bool:
    for v in values:
        try:
            d = fmt.parse(v)
        except ValueError:
            return False
        if not earliest <= d <= latest:
            return False
    return True


@dataclass(frozen=True, slots=True)
class Detection:
    candidates: tuple[str, ...]  # format codes that read every value, in FORMATS order

    @property
    def chosen(self) -> str | None:
        """The format to use, or None when the person must choose (or nothing fits)."""
        return self.candidates[0] if len(self.candidates) == 1 else None


def detect(values: Iterable[str], as_of: date) -> EngineResult[Detection]:
    """Formats that read every non-empty value into [as_of - 15 years, as_of + 1 day]."""
    filled = [v.strip() for v in values if v.strip()]
    earliest, latest = as_of - MAX_AGE, as_of + FUTURE_SLACK
    found = (
        tuple(f.code for f in FORMATS if _reads_all(f, filled, earliest, latest)) if filled else ()
    )
    inputs = {"values": filled, "as_of": as_of}
    return EngineResult[Detection].of(
        Detection(found), engine_version=ENGINE_VERSION, inputs=inputs
    )


__all__ = ["BY_CODE", "ENGINE_VERSION", "FORMATS", "DateFormat", "Detection", "detect", "parse"]
