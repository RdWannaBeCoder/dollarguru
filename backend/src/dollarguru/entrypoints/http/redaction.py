"""Keep tokens, Apple JWTs and challenges out of every log line (CLAUDE.md #7).

Installed as a log-record factory, so it applies to every logger and handler in the process,
including uvicorn's access log and third-party libraries.
"""

from __future__ import annotations

import logging
import re
from typing import Any

REDACTED = "[redacted]"
_PATTERNS = (
    re.compile(r"dg[arc]_[A-Za-z0-9_-]{20,}"),  # our opaque tokens
    re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"),  # JWTs
    re.compile(r"(?i)(bearer\s+)[^\s\"',]+"),
    re.compile(r"(?i)(__host-dg_[a-z_]+=)[^;\s\"',]+"),  # cookies
)
_installed = False


def redact(text: str) -> str:
    for pattern in _PATTERNS:
        text = pattern.sub(lambda m: (m.group(1) if m.groups() else "") + REDACTED, text)
    return text


def install() -> None:
    global _installed  # noqa: PLW0603 - one process-wide hook
    if _installed:
        return
    previous = logging.getLogRecordFactory()

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        try:
            message = record.getMessage()
        except TypeError, ValueError:
            return record
        cleaned = redact(message)
        if cleaned != message:
            record.msg, record.args = cleaned, None
        return record

    logging.setLogRecordFactory(factory)
    _installed = True
