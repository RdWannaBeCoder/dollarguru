"""The parser child process: limits, error codes and what it logs (M1.2 §3.3, rec 8)."""

from __future__ import annotations

import logging
from datetime import date

import pytest

from dollarguru.contexts.connectivity.domain.importers import serialize
from dollarguru.contexts.connectivity.infrastructure.parse_sandbox import (
    Limits,
    ParseError,
    SandboxParser,
)
from support import statements as st

AS_OF = date(2026, 12, 20)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_parses_in_the_child_and_logs_nothing_from_the_file(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    data = st.rbc_csv(account="07777-1234567")
    raw, pages = await SandboxParser().parse(data, as_of=AS_OF, options={}, saved={})
    assert pages is None
    result = serialize.result_from_json(raw)
    assert result.statement is not None
    assert len(result.statement.rows) == len(st.RIVERA_DECEMBER)
    logged = "\n".join(r.getMessage() for r in caplog.records)
    for secret in ("1234567", "TIM HORTONS", "PAYROLL"):
        assert secret not in logged


@pytest.mark.anyio
async def test_pdf_pages_and_text_amounts() -> None:
    parser = SandboxParser()
    _, pages = await parser.parse(st.rbc_chequing_pdf(), as_of=AS_OF, options={}, saved={})
    assert pages == 1
    amounts = await parser.pdf_amounts(st.rbc_chequing_pdf())
    assert "1234.56" in amounts or "1,234.56" in amounts
    assert await parser.pdf_amounts(b"%PDF-1.4 not really") == []


@pytest.mark.anyio
async def test_a_statement_error_comes_back_as_its_code() -> None:
    with pytest.raises(ParseError) as err:
        await SandboxParser().parse(b"\x00\x01\x02", as_of=AS_OF, options={}, saved={})
    assert err.value.code == "unsupported_format"


@pytest.mark.anyio
async def test_wall_clock_limit_is_a_timeout() -> None:
    parser = SandboxParser(Limits(wall_seconds=0.001))
    with pytest.raises(ParseError) as err:
        await parser.parse(st.rbc_csv(), as_of=AS_OF, options={}, saved={})
    assert err.value.code == "parse_timeout"


@pytest.mark.anyio
async def test_a_child_that_cannot_start_is_a_crash() -> None:
    # 16 MiB of address space: the interpreter cannot even start.
    parser = SandboxParser(Limits(address_space=16 * 1024 * 1024))
    with pytest.raises(ParseError) as err:
        await parser.parse(st.rbc_csv(), as_of=AS_OF, options={}, saved={})
    assert err.value.code == "parse_crash"
    with pytest.raises(ParseError):
        await parser.pdf_amounts(st.rbc_chequing_pdf())
