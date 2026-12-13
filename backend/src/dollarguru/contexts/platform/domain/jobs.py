"""Rules for background-job arguments (docs/specs/M0.5.md §4.1).

`procrastinate_jobs` has no household_id and no row-level security, so a job's arguments must
never carry personal or financial data: only ids, dates, small integers and short tokens. The
job looks everything else up inside its own household scope.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date
from uuid import UUID

from dollarguru.core.errors import DomainError

_NAME = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_TOKEN = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,63}$")
_MAX_INT = 1 << 53

type JobArg = str | int | bool | None


class JobArgsError(DomainError):
    """A job argument could carry data that must not sit in the job table."""


def check_job_args(args: Mapping[str, object]) -> dict[str, JobArg]:
    """Validate and normalise job args: UUIDs and dates become strings; anything else is refused."""
    out: dict[str, JobArg] = {}
    for key, value in args.items():
        if not _NAME.fullmatch(key):
            raise JobArgsError(f"job argument name {key!r} is not a lower-case identifier")
        match value:
            case None | bool():
                out[key] = value
            case int():
                if abs(value) > _MAX_INT:
                    raise JobArgsError(f"job argument {key} is out of range")
                out[key] = value
            case UUID():
                out[key] = str(value)
            case date():
                out[key] = value.isoformat()
            case str() if _TOKEN.fullmatch(value):
                out[key] = value
            case _:
                raise JobArgsError(
                    f"job argument {key} must be an id, a date, an int or a short token; "
                    "look other data up inside the job"
                )
    return out
