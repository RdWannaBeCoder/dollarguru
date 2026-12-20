"""Run a statement parser in a resource-limited child process (docs/specs/M1.2.md §3.10).

pdfminer (under pdfplumber) has had denial-of-service bugs on crafted files, and every parser
reads untrusted bytes. So the worker never parses in its own process: a child gets the decrypted
bytes on stdin only, a CPU-time limit, an address-space limit, no file writes, few open files, a
minimal environment and no sockets. A crash, a timeout or a limit hit marks the import failed
(`parse_crash` / `parse_timeout`), and the worker carries on.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import resource
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

log = logging.getLogger(__name__)

CHILD = "dollarguru.contexts.connectivity.infrastructure.parse_child"
CPU_SECONDS = 30
WALL_SECONDS = 60
# Address space, not resident memory: CPython plus pdfminer reserve far more than they touch.
# The worker container's own memory limit bounds what the child can really use.
ADDRESS_SPACE = 1536 * 1024 * 1024
MAX_ANSWER = 64 * 1024 * 1024


class ParseError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class Limits:
    cpu_seconds: int = CPU_SECONDS
    wall_seconds: float = WALL_SECONDS
    address_space: int = ADDRESS_SPACE


def _limit(limits: Limits) -> None:  # pragma: no cover - runs in the child before exec
    resource.setrlimit(resource.RLIMIT_CPU, (limits.cpu_seconds, limits.cpu_seconds))
    resource.setrlimit(resource.RLIMIT_AS, (limits.address_space, limits.address_space))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))  # writes no file
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))  # and no core dump of the decrypted bytes
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))


class SandboxParser:
    def __init__(self, limits: Limits | None = None) -> None:
        self._limits = limits or Limits()

    async def _run(self, header: Mapping[str, Any], data: bytes) -> dict[str, Any]:
        limits = self._limits
        # `-I`: no user site, no PYTHON* variables, script directory not on the path.
        proc = await asyncio.create_subprocess_exec(  # nosec B603 - fixed argv, no shell
            sys.executable,
            "-I",
            "-m",
            CHILD,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
            preexec_fn=lambda: _limit(limits),
            close_fds=True,
        )
        payload = json.dumps(dict(header)).encode() + b"\n" + data
        try:
            out, _ = await asyncio.wait_for(proc.communicate(payload), limits.wall_seconds)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            raise ParseError("parse_timeout") from None
        if proc.returncode != 0 or not out:
            # SIGXCPU (CPU limit) or SIGKILL past the hard limit reads as a timeout.
            code = "parse_timeout" if proc.returncode in (-24, -9) else "parse_crash"
            log.warning("statement parser child ended with %s", proc.returncode)
            raise ParseError(code)
        if len(out) > MAX_ANSWER:
            raise ParseError("parse_crash")
        answer: dict[str, Any] = json.loads(out)
        if not answer.get("ok"):
            raise ParseError(str(answer.get("code") or "parse_crash"))
        return answer

    async def parse(
        self,
        data: bytes,
        *,
        as_of: date,
        options: Mapping[str, Any],
        saved: Mapping[str, Mapping[str, Any]],
    ) -> tuple[dict[str, Any], int | None]:
        """The ParseResult as JSON (`serialize.result_to_json`) and the PDF's page count."""
        header = {"mode": "parse", "as_of": as_of.isoformat(), "options": options, "saved": saved}
        answer = await self._run(header, data)
        return answer["result"], answer.get("pages")

    async def pdf_amounts(self, data: bytes) -> list[str]:
        """Every number printed in the PDF's text layer (empty when it has none)."""
        try:
            answer = await self._run({"mode": "pdf_amounts"}, data)
        except ParseError as exc:
            if exc.code in ("parse_timeout", "parse_crash"):
                raise
            return []
        return list(answer["amounts"])
