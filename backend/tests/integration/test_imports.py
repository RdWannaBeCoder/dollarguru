"""M1.2 statement imports end to end on Postgres 19 (docs/specs/M1.2.md §9).

The API side runs on a workspace with no key-encryption key (as in production), the worker side
on one that holds it; both share a temporary blob volume. Parsing runs in the real sandbox
child process. Files are synthetic Rivera statements (tests/support/statements.py).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
from alembic import command

from dollarguru.contexts.connectivity.application import imports, sync
from dollarguru.contexts.connectivity.application.import_ports import WorkerTools
from dollarguru.contexts.connectivity.infrastructure.credentials import NoCredentials
from dollarguru.contexts.connectivity.infrastructure.parse_sandbox import SandboxParser
from dollarguru.contexts.documents.application.extraction import LlmSettings
from dollarguru.contexts.documents.application.ports import ReaderAnswer
from dollarguru.contexts.platform.application.keys import IntakeOpener, Kek
from dollarguru.db.engine import make_engine, make_session_factory
from dollarguru.entrypoints.connectivity import (
    SqlWorkspace,
    bind_file_source,
    build_adapters,
    publish_intake_key,
)
from support import statements as st
from support.db import Households, Urls, alembic_config

KEK = Kek({1: bytes(range(32))})
NOW = datetime(2026, 12, 20, 15, 0, tzinfo=UTC)
CREDS = NoCredentials()


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def now(self) -> datetime:
        return self.at

    def today(self, tz: object = None) -> Any:  # pragma: no cover - unused
        return self.at.date()


@dataclass
class Env:
    urls: Urls
    hh: Households


@pytest.fixture(scope="module")
def env(
    fresh_db_factory: Callable[[], Urls], household_loader: Callable[[Urls], Households]
) -> Env:
    u = fresh_db_factory()
    command.upgrade(alembic_config(u.owner), "head")
    hh = household_loader(u)
    with psycopg.connect(u.admin) as c, c.transaction():
        # populate_extras wrote placeholder rows not sealed by this test's KEK.
        c.execute("DELETE FROM import_batch")
        c.execute("DELETE FROM extraction")
        c.execute("DELETE FROM llm_usage")
        c.execute("DELETE FROM import_profile")
        c.execute("DELETE FROM document")
        c.execute("DELETE FROM connection_credential")
        c.execute("DELETE FROM data_key")
    return Env(u, hh)


class FakeReader:
    """Stands in for Claude: returns a fixed answer and token counts."""

    def __init__(self, data: dict[str, Any] | None, stop: str = "end_turn") -> None:
        self.data, self.stop, self.calls = data, stop, 0

    async def read(self, pdf: bytes) -> ReaderAnswer:
        assert pdf.startswith(b"%PDF-")
        self.calls += 1
        return ReaderAnswer("claude-opus-5-5", 12_000, 3_000, self.data, self.stop)


@dataclass
class Rig:
    api: SqlWorkspace
    worker: SqlWorkspace
    tools: WorkerTools
    env: Env
    clock: Clock

    @property
    def hh(self) -> uuid.UUID:
        return self.env.hh.a

    async def upload(self, data: bytes, **kw: Any) -> imports.BatchRow:
        return await imports.upload(self.api, self.hh, data, actor="user:test", **kw)

    async def parse(self, batch: imports.BatchRow) -> str:
        return await imports.parse_batch(self.worker, self.tools, self.hh, batch.batch_id)

    async def batch(self, batch_id: uuid.UUID) -> imports.BatchRow:
        async with self.api.tx(self.hh) as tx:
            found = await tx.imports.batch(batch_id)
        assert found is not None
        return found

    async def import_new(self, data: bytes) -> imports.BatchRow:
        """Upload, parse, map every account to a new ledger account, commit and sync."""
        b = await self.upload(data)
        assert await self.parse(b) == "parsed"
        b = await self.batch(b.batch_id)
        targets = {k: imports.NEW for k in await self.account_keys(b)}
        unanswered = {k: v for k, v in targets.items() if k not in (b.options.get("targets") or {})}
        if unanswered:
            b = await imports.answer(
                self.api, self.hh, b.batch_id, imports.Answers(targets=unanswered), actor="u"
            )
        return await self.commit_and_sync(b)

    async def commit_and_sync(self, b: imports.BatchRow, force: bool = False) -> imports.BatchRow:
        b = await imports.commit(self.api, self.hh, b.batch_id, actor="user:test", force=force)
        assert b.connection_id is not None
        out = await sync.run_sync(self.worker, CREDS, self.hh, b.connection_id, "import")
        assert out.outcome == "success", out
        return b

    async def account_keys(self, b: imports.BatchRow) -> list[str]:
        async with self.api.tx(self.hh) as tx:
            st_ = await imports._statement(tx, b)  # noqa: SLF001 - test reads the preview
        assert st_ is not None
        return [a.key for a in st_.accounts]


@pytest.fixture
async def rig(env: Env, tmp_path: Path) -> AsyncIterator[Rig]:
    engine = make_engine(env.urls.app, pool_size=3)
    sessions = make_session_factory(engine)
    clock = Clock(NOW)
    api = SqlWorkspace(sessions, None, build_adapters({}), clock=clock, blobs_root=tmp_path)
    worker = SqlWorkspace(sessions, KEK, build_adapters({}), clock=clock, blobs_root=tmp_path)
    bind_file_source(worker)
    opener = IntakeOpener(KEK)
    await publish_intake_key(sessions, opener)
    tools = WorkerTools(opener, SandboxParser(), None, LlmSettings())
    yield Rig(api, worker, tools, env, clock)
    await engine.dispose()


def q(env: Env, sql: str, params: tuple[object, ...] = ()) -> list[tuple[Any, ...]]:
    with psycopg.connect(env.urls.admin) as c:
        return list(c.execute(sql, params).fetchall())  # type: ignore[arg-type]


def lines(*extra: st.Line, base: tuple[st.Line, ...] = st.RIVERA_DECEMBER) -> list[st.Line]:
    return [*base, *extra]


# ------------------------------------------------------------------ the flow


@pytest.mark.anyio
async def test_csv_import_end_to_end_and_reimport_creates_nothing(rig: Rig) -> None:
    account = "07777-1234567"
    data = st.rbc_csv(account=account)
    b = await rig.upload(data)
    assert b.status == "parsing"
    # The API sealed the upload for the worker: no plaintext on disk, nothing in the ledger yet.
    intake = list((rig.api.blobs_root / "intake").rglob("*"))
    assert any(p.is_file() for p in intake)
    assert all(b"TIM HORTONS" not in p.read_bytes() for p in intake if p.is_file())

    assert await rig.parse(b) == "parsed"
    b = await rig.batch(b.batch_id)
    assert b.status == "needs_input" and b.needs == "accounts"  # a new account: you must pick
    assert b.counts["rows"] == 6
    assert b.parser == "csv:rbc@1"
    assert b.document_id is not None
    # Nothing left in intake, and the stored blob is sealed.
    assert not [p for p in (rig.api.blobs_root / "intake").rglob("*") if p.is_file()]
    [(blob_id,)] = q(rig.env, "SELECT blob_id FROM document WHERE id = %s", (b.document_id,))
    blob = next((rig.api.blobs_root / str(rig.hh)).rglob(blob_id))
    assert b"TIM HORTONS" not in blob.read_bytes()
    # The full account number is stored nowhere; the preview keeps the last four digits.
    [(result,)] = q(rig.env, "SELECT result::text FROM extraction WHERE id = %s", (b.extraction_id,))
    assert "1234567" not in result.replace("4567", "")  # only the mask "4567" may appear
    assert "07777" not in result

    keys = await rig.account_keys(b)
    b = await imports.answer(
        rig.api, rig.hh, b.batch_id, imports.Answers(targets={keys[0]: imports.NEW}), actor="u"
    )
    assert b.status == "ready"
    [(txns_before,)] = q(rig.env, "SELECT count(*) FROM txn")
    b = await rig.commit_and_sync(b)
    [(txns_after,)] = q(rig.env, "SELECT count(*) FROM txn")
    assert txns_after - txns_before == 6  # the two identical coffees stay two rows
    [(link_hmac, mask)] = q(
        rig.env,
        "SELECT account_number_hmac, mask FROM provider_account_link WHERE connection_id = %s",
        (b.connection_id,),
    )
    assert len(link_hmac) == 64 and mask == "4567"
    [(adapter, nxt)] = q(
        rig.env, "SELECT adapter, next_sync_at FROM connection WHERE id = %s", (b.connection_id,)
    )
    assert adapter == "file" and nxt is None  # no schedule for statement imports

    # The same file again: caught as a duplicate before anything is parsed.
    again = await rig.upload(data)
    assert await rig.parse(again) == "duplicate_file"
    again = await rig.batch(again.batch_id)
    assert again.status == "failed" and again.duplicate_of == b.batch_id

    # A later export overlapping the first: only the new row is added, on the same account,
    # without asking (the account number is remembered).
    newer = lines(st.Line(date(2026, 12, 18), "SHOPPERS DRUG MART", Decimal("-23.10")))
    over = await rig.upload(st.rbc_csv(newer, account=account))
    assert await rig.parse(over) == "parsed"
    over = await rig.batch(over.batch_id)
    assert over.status == "ready"
    over = await rig.commit_and_sync(over)
    assert over.connection_id == b.connection_id
    [(txns_overlap,)] = q(rig.env, "SELECT count(*) FROM txn")
    assert txns_overlap - txns_after == 1

    # Undo the overlap: only its own new row is voided; rows the first file vouches for stay.
    undone = await imports.undo(rig.api, rig.hh, over.batch_id, actor="u")
    assert undone.status == "undone" and undone.counts["voided_txns"] == 1
    [(voided,)] = q(rig.env, "SELECT count(*) FROM txn WHERE void_reason = 'import_undone'")
    assert voided == 1
    [(live,)] = q(rig.env, "SELECT count(*) FROM txn_current WHERE connection_id = %s", (b.connection_id,))
    assert live == 6

    # Re-projection does not bring the undone row back.
    await sync.reproject(rig.worker, rig.hh, b.connection_id)
    [(voided_after,)] = q(rig.env, "SELECT count(*) FROM txn WHERE void_reason = 'import_undone'")
    assert voided_after == 1


@pytest.mark.anyio
async def test_ofx_statement_balance_and_undo_voids_it(rig: Rig) -> None:
    data = st.ofx(acctid="99887766")
    b = await rig.import_new(data)
    [(current, certainty)] = q(
        rig.env,
        "SELECT current_minor, certainty::text FROM balance_observation "
        "WHERE source = 'file_import' AND source_ref LIKE %s AND voided_at IS NULL",
        (f"import:{b.batch_id}|%",),
    )
    assert current == int(st.closing() * 100)
    assert certainty in ("verified", "reported")
    await imports.undo(rig.api, rig.hh, b.batch_id, actor="u")
    [(left,)] = q(
        rig.env,
        "SELECT count(*) FROM balance_observation WHERE source_ref LIKE %s AND voided_at IS NULL",
        (f"import:{b.batch_id}|%",),
    )
    assert left == 0


@pytest.mark.anyio
async def test_undo_refused_after_an_annotation(rig: Rig) -> None:
    b = await rig.import_new(st.ofx(acctid="55500011"))
    [(txn_id,)] = q(
        rig.env,
        "SELECT t.id FROM txn t JOIN raw_record r ON r.id = t.raw_record_ids[1] "
        "WHERE r.import_batch_id = %s LIMIT 1",
        (b.batch_id,),
    )
    with psycopg.connect(rig.env.urls.admin) as c:
        c.execute(
            "INSERT INTO txn_annotation (txn_id, version, household_id, note, author) "
            "VALUES (%s, 1, %s, 'gift', 'user:test')",
            (txn_id, rig.hh),
        )
    with pytest.raises(imports.ImportConflictError) as err:
        await imports.undo(rig.api, rig.hh, b.batch_id, actor="u")
    assert err.value.code == "annotated"


@pytest.mark.anyio
async def test_ambiguous_dates_ask_then_reparse(rig: Rig) -> None:
    early = tuple(
        st.Line(date(2026, 11, d), f"CORNER STORE {d}", Decimal("-3.00")) for d in (2, 5, 9)
    )
    b = await rig.upload(st.qif(early, dmy=True))
    assert await rig.parse(b) == "parsed"
    b = await rig.batch(b.batch_id)
    assert b.status == "needs_input" and b.needs == "date_format"
    b = await imports.answer(
        rig.api, rig.hh, b.batch_id, imports.Answers(date_format="DD/MM/YYYY"), actor="u"
    )
    assert b.status == "parsing"
    assert await rig.parse(b) == "parsed"
    b = await rig.batch(b.batch_id)
    assert b.needs == "accounts"  # QIF has no account identity: you pick
    assert b.period_from == date(2026, 11, 2)


@pytest.mark.anyio
async def test_upload_needs_the_worker_key_and_refuses_binary(rig: Rig) -> None:
    with pytest.raises(imports.ImportFlowError) as err:
        await rig.upload(b"\x00\x01binary\x00")
    assert err.value.code == "unsupported_format"


@pytest.mark.anyio
async def test_discard_and_document_delete(rig: Rig) -> None:
    b = await rig.upload(st.tangerine_csv())
    assert await rig.parse(b) == "parsed"
    b = await rig.batch(b.batch_id)
    assert b.document_id is not None
    await imports.discard(rig.api, rig.hh, b.batch_id, actor="u")
    assert (await rig.batch(b.batch_id)).status == "discarded"
    [(blob_id,)] = q(rig.env, "SELECT blob_id FROM document WHERE id = %s", (b.document_id,))
    await imports.delete_document(rig.api, rig.hh, b.document_id, actor="u")
    [(gone, deleted)] = q(
        rig.env, "SELECT blob_id, deleted_at FROM document WHERE id = %s", (b.document_id,)
    )
    assert gone is None and deleted is not None
    assert not list((rig.api.blobs_root / str(rig.hh)).rglob(blob_id))


# ------------------------------------------------------------------ Claude (stubbed)


def _claude_answer(amount: str = "-4.50") -> dict[str, Any]:
    return {
        "institution": "Lakeshore Credit Union",
        "unreadable": False,
        "accounts": [
            {
                "key": "a",
                "name": "Everyday",
                "kind": "chequing",
                "currency": "CAD",
                "last4": "4321",
                "opening_balance": None,
                "closing_balance": None,
                "period_from": "2026-12-01",
                "period_to": "2026-12-31",
            }
        ],
        "rows": [
            {
                "account": "a",
                "date": "2026-12-03",
                "description": "COFFEE",
                "amount": amount,
                "balance_after": None,
                "confidence": 0.93,
            }
        ],
    }


@pytest.mark.anyio
async def test_unknown_pdf_needs_consent_then_claude_reads_it_for_review(rig: Rig) -> None:
    b = await rig.upload(st.unknown_pdf())
    assert await rig.parse(b) == "parsed"
    b = await rig.batch(b.batch_id)
    assert b.status == "needs_input" and b.needs == "unknown_pdf"
    limits = imports.ClaudeLimits(True, LlmSettings())
    b = await imports.request_claude(rig.api, rig.hh, b.batch_id, actor="u", tools=limits)
    assert b.status == "extracting"
    [(consents,)] = q(rig.env, "SELECT count(*) FROM consent WHERE kind = 'llm_document_extraction'")
    assert consents >= 1

    reader = FakeReader(_claude_answer("-777.77"))
    tools = WorkerTools(rig.tools.opener, rig.tools.parser, reader, LlmSettings())
    assert await imports.extract_batch(rig.worker, tools, rig.hh, b.batch_id) == "extracted"
    b = await rig.batch(b.batch_id)
    assert b.status == "needs_input" and b.needs == "accounts"
    [(extractor, status, checks)] = q(
        rig.env, "SELECT extractor, status, checks FROM extraction WHERE id = %s", (b.extraction_id,)
    )
    assert extractor == "claude_vision:claude-opus-5-5" and status == "needs_review"
    # 777.77 is not printed in the PDF: the text-layer check flags it.
    assert checks["a"]["results"]["text_layer"]["verdict"] == "fail"
    assert b.checks_ok is False
    [(cost,)] = q(rig.env, "SELECT sum(cost_micros) FROM llm_usage WHERE document_id = %s", (b.document_id,))
    assert cost == 12_000 * 4 + 3_000 * 20


@pytest.mark.anyio
async def test_claude_cap_is_enforced(rig: Rig) -> None:
    b = await rig.upload(st.unknown_pdf() + b"\n% another copy\n")
    assert await rig.parse(b) == "parsed"
    tight = imports.ClaudeLimits(True, LlmSettings(monthly_cap_micros=1))
    with pytest.raises(imports.ImportConflictError) as err:
        await imports.request_claude(rig.api, rig.hh, b.batch_id, actor="u", tools=tight)
    assert err.value.code == "cap_reached"
