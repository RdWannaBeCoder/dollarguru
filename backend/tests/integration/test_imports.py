"""M1.2 statement imports end to end on Postgres 19 (docs/specs/M1.2.md §9).

The API side runs on a workspace with no key-encryption key (as in production), the worker side
on one that holds it; both share a temporary blob volume. Parsing runs in the real sandbox
child process. Files are synthetic Rivera statements (tests/support/statements.py).
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
import yaml
from alembic import command
from fastapi.testclient import TestClient

from dollarguru.contexts.connectivity.application import entries, imports, sync
from dollarguru.contexts.connectivity.application.import_ports import BatchRow, WorkerTools
from dollarguru.contexts.connectivity.infrastructure.credentials import NoCredentials
from dollarguru.contexts.connectivity.infrastructure.parse_sandbox import SandboxParser
from dollarguru.contexts.documents.application.extraction import LlmSettings
from dollarguru.contexts.documents.application.ports import ReaderAnswer
from dollarguru.contexts.ledger.application.accounts import InvalidInputError
from dollarguru.contexts.ledger.application.classification import classify
from dollarguru.contexts.ledger.infrastructure.classify_store import SqlClassifyStore
from dollarguru.contexts.platform.application.keys import IntakeOpener, Kek
from dollarguru.core.ids import HouseholdId, UserId
from dollarguru.db.engine import make_engine, make_session_factory
from dollarguru.db.session import job_scope
from dollarguru.db.settings import DatabaseSettings
from dollarguru.db.web import Principal, current_principal
from dollarguru.entrypoints.api import create_app
from dollarguru.entrypoints.connectivity import (
    RIVERA,
    SqlWorkspace,
    bind_file_source,
    build_adapters,
    publish_intake_key,
)
from support import investment_statements as inv
from support import statements as st
from support.db import Households, Urls, alembic_config
from support.privacy import set_level

KEK = Kek({1: bytes(range(32))})
NOW = datetime(2026, 12, 20, 15, 0, tzinfo=UTC)
CREDS = NoCredentials()
_IDS = uuid.UUID(yaml.safe_load(RIVERA.read_text())["meta"]["id_namespace"])
ALEX, SAM = uuid.uuid5(_IDS, "user:alex_user"), uuid.uuid5(_IDS, "user:sam_user")
ACTOR = f"user:{ALEX}"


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
        c.execute("DELETE FROM category_suggestion")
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
    def actor(self) -> str:
        return f"user:{self.api.user_id}"

    def as_user(self, user: uuid.UUID) -> Rig:
        return replace(self, api=self.api.as_user(user))

    @property
    def hh(self) -> uuid.UUID:
        return self.env.hh.a

    async def upload(self, data: bytes, **kw: Any) -> BatchRow:
        return await imports.upload(self.api, self.hh, data, actor=self.actor, **kw)

    async def parse(self, batch: BatchRow) -> str:
        return await imports.parse_batch(self.worker, self.tools, self.hh, batch.batch_id)

    async def batch(self, batch_id: uuid.UUID) -> BatchRow:
        async with self.api.tx(self.hh) as tx:
            found = await tx.imports.batch(batch_id)
        assert found is not None
        return found

    async def batch_in(self, household: uuid.UUID, batch_id: uuid.UUID) -> BatchRow:
        async with self.api.tx(household) as tx:
            found = await tx.imports.batch(batch_id)
        assert found is not None
        return found

    async def import_new(self, data: bytes) -> BatchRow:
        """Upload, parse, map every account to a new ledger account, commit and sync."""
        b = await self.upload(data)
        assert await self.parse(b) == "parsed"
        b = await self.batch(b.batch_id)
        targets = dict.fromkeys(await self.account_keys(b), imports.NEW)
        unanswered = {k: v for k, v in targets.items() if k not in (b.options.get("targets") or {})}
        if unanswered:
            b = await imports.answer(
                self.api, self.hh, b.batch_id, imports.Answers(targets=unanswered), actor=self.actor
            )
        return await self.commit_and_sync(b)

    async def commit_and_sync(self, b: BatchRow, force: bool = False) -> BatchRow:
        b = await imports.commit(self.api, self.hh, b.batch_id, actor=self.actor, force=force)
        assert b.connection_id is not None
        out = await sync.run_sync(self.worker, CREDS, self.hh, b.connection_id, "import")
        assert out.outcome == "success", out
        return b

    async def account_keys(self, b: BatchRow) -> list[str]:
        async with self.api.tx(self.hh) as tx:
            st_ = await imports._statement(tx, b)
        assert st_ is not None
        return [a.key for a in st_.accounts]


@pytest.fixture
async def rig(env: Env, tmp_path: Path) -> AsyncIterator[Rig]:
    engine = make_engine(env.urls.app, pool_size=3)
    sessions = make_session_factory(engine)
    clock = Clock(NOW)
    api = SqlWorkspace(sessions, None, build_adapters({}), clock=clock, blobs_root=tmp_path)
    worker = SqlWorkspace(
        sessions, KEK, build_adapters({}), clock=clock, blobs_root=tmp_path, jobs=True
    )
    bind_file_source(worker)
    opener = IntakeOpener(KEK)
    await publish_intake_key(sessions, opener)
    tools = WorkerTools(opener, SandboxParser(), None, LlmSettings())
    yield Rig(api.as_user(ALEX), worker, tools, env, clock)
    await engine.dispose()


def q(env: Env, sql: str, params: tuple[object, ...] = ()) -> list[tuple[Any, ...]]:
    with psycopg.connect(env.urls.admin) as c:
        return list(c.execute(sql, params).fetchall())  # type: ignore[arg-type]


def lines(*extra: st.Line, base: tuple[st.Line, ...] = st.RIVERA_DECEMBER) -> list[st.Line]:
    return [*base, *extra]


# ------------------------------------------------------------------ the flow


@pytest.mark.anyio
async def test_csv_import_end_to_end_and_reimport_creates_nothing(rig: Rig) -> None:  # noqa: PLR0915 - one story, step by step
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
    assert b.status == "needs_input"
    assert b.needs == "accounts"
    assert b.counts["rows"] == 6
    assert b.parser == "csv:rbc@1"
    assert b.document_id is not None
    # Nothing left in intake, and the stored blob is sealed.
    assert not [p for p in (rig.api.blobs_root / "intake").rglob("*") if p.is_file()]
    [(blob_id,)] = q(rig.env, "SELECT blob_id FROM document WHERE id = %s", (b.document_id,))
    blob = next((rig.api.blobs_root / str(rig.hh)).rglob(blob_id))
    assert b"TIM HORTONS" not in blob.read_bytes()
    # The full account number is stored nowhere; the preview keeps the last four digits.
    [(result,)] = q(
        rig.env, "SELECT result::text FROM extraction WHERE id = %s", (b.extraction_id,)
    )
    assert "1234567" not in result.replace("4567", "")  # only the mask "4567" may appear
    assert "07777" not in result

    keys = await rig.account_keys(b)
    b = await imports.answer(
        rig.api, rig.hh, b.batch_id, imports.Answers(targets={keys[0]: imports.NEW}), actor=ACTOR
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
    assert len(link_hmac) == 64
    assert mask == "4567"
    [(adapter, nxt)] = q(
        rig.env, "SELECT adapter, next_sync_at FROM connection WHERE id = %s", (b.connection_id,)
    )
    assert adapter == "file"
    assert nxt is None

    # The same file again: caught as a duplicate before anything is parsed.
    again = await rig.upload(data)
    assert await rig.parse(again) == "duplicate_file"
    again = await rig.batch(again.batch_id)
    assert again.status == "failed"
    assert again.duplicate_of == b.batch_id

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
    undone = await imports.undo(rig.api, rig.hh, over.batch_id, actor=ACTOR)
    assert undone.status == "undone"
    assert undone.counts["voided_txns"] == 1
    [(voided,)] = q(rig.env, "SELECT count(*) FROM txn WHERE void_reason = 'import_undone'")
    assert voided == 1
    [(live,)] = q(
        rig.env, "SELECT count(*) FROM txn_current WHERE connection_id = %s", (b.connection_id,)
    )
    assert live == 6

    # Re-projection does not bring the undone row back.
    assert b.connection_id is not None
    await sync.reproject(rig.worker, rig.hh, b.connection_id)
    [(voided_after,)] = q(rig.env, "SELECT count(*) FROM txn WHERE void_reason = 'import_undone'")
    assert voided_after == 1


async def _ready_as_new(rig: Rig, data: bytes) -> tuple[BatchRow, str]:
    b = await rig.upload(data)
    assert await rig.parse(b) == "parsed"
    b = await rig.batch(b.batch_id)
    [key] = await rig.account_keys(b)
    targets = imports.Answers(targets={key: imports.NEW})
    return await imports.answer(rig.api, rig.hh, b.batch_id, targets, actor=rig.actor), key


async def _new_account(rig: Rig, b: BatchRow, names: dict[str, str] | None = None) -> str:
    """Commit, and return the name of the account the import created."""
    b = await imports.commit(rig.api, rig.hh, b.batch_id, actor=rig.actor, names=names)
    [mapped] = b.options["accounts"].values()
    [(name,)] = q(rig.env, "SELECT name FROM account WHERE id = %s", (mapped["account_id"],))
    return name


@pytest.mark.anyio
async def test_new_accounts_from_pdfs_get_names_that_tell_them_apart(rig: Rig) -> None:
    """A bank's PDF has no account name or number we read: every one was "Imported account"."""
    with psycopg.connect(rig.env.urls.admin) as c:
        c.execute(
            "INSERT INTO institution (id, key, name, country, kind) "
            "VALUES (gen_random_uuid(), 'rbc', 'RBC Royal Bank', 'CA', 'bank') "
            "ON CONFLICT (key) DO NOTHING"
        )
    first, _ = await _ready_as_new(rig, st.rbc_chequing_pdf())
    second, _ = await _ready_as_new(rig, st.rbc_chequing_pdf(opening=Decimal("6000.00")))
    names = [await _new_account(rig, first), await _new_account(rig, second)]
    assert names == ["RBC Royal Bank chequing", "RBC Royal Bank chequing 2"]


@pytest.mark.anyio
async def test_a_new_account_can_be_named_when_importing(rig: Rig) -> None:
    b, key = await _ready_as_new(rig, st.rbc_chequing_pdf(opening=Decimal("7000.00")))
    with pytest.raises(imports.ImportFlowError) as unknown:
        await imports.commit(rig.api, rig.hh, b.batch_id, actor=ACTOR, names={"9": "Bills"})
    assert unknown.value.code == "unknown_account_key"
    with pytest.raises(imports.ImportFlowError) as blank:
        await imports.commit(rig.api, rig.hh, b.batch_id, actor=ACTOR, names={key: "  "})
    assert blank.value.code == "bad_name"
    assert await _new_account(rig, b, {key: "  Joint   chequing "}) == "Joint chequing"


@pytest.mark.anyio
async def test_importing_into_an_existing_account_never_renames_it(rig: Rig) -> None:
    b, _ = await _ready_as_new(rig, st.rbc_chequing_pdf(opening=Decimal("8000.00")))
    assert await _new_account(rig, b) != "Other"
    [mapped] = (await rig.batch(b.batch_id)).options["accounts"].values()
    again, key = await _ready_as_new(rig, st.rbc_chequing_pdf(opening=Decimal("8100.00")))
    targets = imports.Answers(targets={key: mapped["account_id"]})
    again = await imports.answer(rig.api, rig.hh, again.batch_id, targets, actor=ACTOR)
    with pytest.raises(imports.ImportFlowError) as refused:
        await imports.commit(rig.api, rig.hh, again.batch_id, actor=ACTOR, names={key: "Other"})
    assert refused.value.code == "name_needs_new_account"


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
    await imports.undo(rig.api, rig.hh, b.batch_id, actor=ACTOR)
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
        await imports.undo(rig.api, rig.hh, b.batch_id, actor=ACTOR)
    assert err.value.code == "annotated"


@pytest.mark.anyio
async def test_automatic_categories_do_not_block_undo(rig: Rig) -> None:
    b = await rig.import_new(st.ofx(acctid="55500012"))
    rows = q(
        rig.env,
        "SELECT t.id, t.posted_on FROM txn t JOIN raw_record r ON r.id = t.raw_record_ids[1] "
        "WHERE r.import_batch_id = %s",
        (b.batch_id,),
    )
    async with job_scope(rig.api.sessions, HouseholdId(rig.hh)) as session:
        store = SqlClassifyStore(session)
        assert (await classify(store, (date.min, date.max), now=datetime.now(UTC))).changed
    await imports.undo(rig.api, rig.hh, b.batch_id, actor=ACTOR)
    [(payload,)] = q(
        rig.env,
        "SELECT payload FROM outbox_event WHERE type = 'ledger.transactions_changed' "
        "ORDER BY id DESC LIMIT 1",
    )
    days = [r[1] for r in rows]
    assert (payload["from"], payload["to"]) == (min(days).isoformat(), max(days).isoformat())


@pytest.mark.anyio
async def test_ambiguous_dates_ask_then_reparse(rig: Rig) -> None:
    early = tuple(
        st.Line(date(2026, 11, d), f"CORNER STORE {d}", Decimal("-3.00")) for d in (2, 5, 9)
    )
    b = await rig.upload(st.qif(early, dmy=True))
    assert await rig.parse(b) == "parsed"
    b = await rig.batch(b.batch_id)
    assert b.status == "needs_input"
    assert b.needs == "date_format"
    b = await imports.answer(
        rig.api, rig.hh, b.batch_id, imports.Answers(date_format="DD/MM/YYYY"), actor=ACTOR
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
    await imports.discard(rig.api, rig.hh, b.batch_id, actor=ACTOR)
    assert (await rig.batch(b.batch_id)).status == "discarded"
    [(blob_id,)] = q(rig.env, "SELECT blob_id FROM document WHERE id = %s", (b.document_id,))
    await imports.delete_document(rig.api, rig.hh, b.document_id, actor=ACTOR)
    [(gone, deleted)] = q(
        rig.env, "SELECT blob_id, deleted_at FROM document WHERE id = %s", (b.document_id,)
    )
    assert gone is None
    assert deleted is not None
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
                "plan": "none",
                "cash_balance": "",
            }
        ],
        "positions": [],
        "gics": [],
        "rows": [
            {
                "account": "a",
                "date": "2026-12-03",
                "description": "COFFEE",
                "amount": amount,
                "balance_after": None,
                "confidence": 0.93,
                "activity": "none",
            }
        ],
    }


@pytest.mark.anyio
async def test_unknown_pdf_needs_consent_then_claude_reads_it_for_review(rig: Rig) -> None:
    b = await rig.upload(st.unknown_pdf())
    assert await rig.parse(b) == "parsed"
    b = await rig.batch(b.batch_id)
    assert b.status == "needs_input"
    assert b.needs == "unknown_pdf"
    limits = imports.ClaudeLimits(True, LlmSettings())
    b = await imports.request_claude(rig.api, rig.hh, b.batch_id, actor=ACTOR, tools=limits)
    assert b.status == "extracting"
    [(consents,)] = q(
        rig.env, "SELECT count(*) FROM consent WHERE kind = 'llm_document_extraction'"
    )
    assert consents >= 1

    reader = FakeReader(_claude_answer("-777.77"))
    tools = WorkerTools(rig.tools.opener, rig.tools.parser, reader, LlmSettings())
    assert await imports.extract_batch(rig.worker, tools, rig.hh, b.batch_id) == "extracted"
    b = await rig.batch(b.batch_id)
    assert b.status == "needs_input"
    assert b.needs == "accounts"
    [(extractor, status, checks)] = q(
        rig.env,
        "SELECT extractor, status, checks FROM extraction WHERE id = %s",
        (b.extraction_id,),
    )
    assert extractor == "claude_vision:claude-opus-5-5"
    assert status == "needs_review"
    # 777.77 is not printed in the PDF: the text-layer check flags it.
    assert checks["a"]["results"]["text_layer"]["verdict"] == "fail"
    assert b.checks_ok is False
    [(cost,)] = q(
        rig.env, "SELECT sum(cost_micros) FROM llm_usage WHERE document_id = %s", (b.document_id,)
    )
    assert cost == 12_000 * 4 + 3_000 * 20


@pytest.mark.anyio
async def test_claude_cap_is_enforced(rig: Rig) -> None:
    b = await rig.upload(st.unknown_pdf() + b"\n% another copy\n")
    assert await rig.parse(b) == "parsed"
    tight = imports.ClaudeLimits(True, LlmSettings(monthly_cap_micros=1))
    with pytest.raises(imports.ImportConflictError) as err:
        await imports.request_claude(rig.api, rig.hh, b.batch_id, actor=ACTOR, tools=tight)
    assert err.value.code == "cap_reached"


# ------------------------------------------------------------ investment statements (M1.4)


async def _read(rig: Rig, pdf: bytes, data: dict[str, Any], *, new: bool = True) -> BatchRow:
    """Upload, agree, let the fake Claude answer, and map every account to a new one."""
    b = await rig.upload(pdf)
    assert await rig.parse(b) == "parsed"
    limits = imports.ClaudeLimits(True, LlmSettings())
    await imports.request_claude(rig.api, rig.hh, b.batch_id, actor=ACTOR, tools=limits)
    tools = WorkerTools(rig.tools.opener, rig.tools.parser, FakeReader(data), LlmSettings())
    assert await imports.extract_batch(rig.worker, tools, rig.hh, b.batch_id) == "extracted"
    b = await rig.batch(b.batch_id)
    if not new:
        return b
    targets = dict.fromkeys(await rig.account_keys(b), imports.NEW)
    return await imports.answer(
        rig.api, rig.hh, b.batch_id, imports.Answers(targets=targets), actor=ACTOR
    )


async def _commit(rig: Rig, b: BatchRow, *, keep: bool, force: bool = False) -> BatchRow:
    b = await imports.commit(
        rig.api, rig.hh, b.batch_id, actor=ACTOR, include_positions=keep, force=force
    )
    assert b.connection_id is not None
    out = await sync.run_sync(rig.worker, CREDS, rig.hh, b.connection_id, "import")
    assert out.outcome == "success", out
    return await rig.batch(b.batch_id)


def _booked(env: Env, b: BatchRow) -> list[tuple[Any, ...]]:
    [mapped] = b.options["accounts"].values()
    return q(
        env,
        "SELECT t.description_raw, t.amount_minor, t.kind::text, e.provider_category "
        "FROM txn t LEFT JOIN txn_enrichment e ON e.txn_id = t.id "
        "WHERE t.account_id = %s AND t.voided_at IS NULL ORDER BY t.posted_on",
        (mapped["account_id"],),
    )


def _new(env: Env, b: BatchRow) -> tuple[Any, ...]:
    [mapped] = b.options["accounts"].values()
    [row] = q(
        env,
        "SELECT a.kind::text, a.registered_plan::text, (SELECT current_minor FROM "
        "balance_observation WHERE account_id = a.id) FROM account a WHERE a.id = %s",
        (mapped["account_id"],),
    )
    return row


def _holdings(env: Env, b: BatchRow) -> int:
    [(n,)] = q(
        env,
        "SELECT count(*) FROM raw_record r WHERE r.kind = 'holding' "
        "AND r.external_id LIKE %s || ':%%'",
        (str(b.batch_id),),
    )
    return int(n)


@pytest.mark.anyio
async def test_fund_statement_books_only_what_crosses_the_account(rig: Rig) -> None:
    b = await _read(rig, *inv.fund_statement())
    # Instructions printed in the file stay data: the checks and amounts are the statement's.
    assert b.checks_ok is True, b
    assert (b.counts["positions"], b.counts["gics"]) == (1, 0)
    view = await imports.investments(rig.api, rig.hh, b.batch_id)
    assert [(r.activity, r.enters_ledger) for r in view.rows] == [
        ("contribution", True),
        ("buy", False),
        ("reinvestment", False),
    ]
    b = await _commit(rig, b, keep=True)
    assert _new(rig.env, b) == ("investment", "TFSA", 128_608)
    assert _booked(rig.env, b) == [("CONTRIBUTION", 25_000, "transfer", "INVESTMENT_CONTRIBUTION")]
    assert _holdings(rig.env, b) == 1
    # Undone: the kept position still points at an import marked undone.
    undone = await imports.undo(rig.api, rig.hh, b.batch_id, actor=ACTOR)
    assert undone.status == "undone"
    assert _booked(rig.env, b) == []
    [(status,)] = q(
        rig.env,
        "SELECT DISTINCT b.status FROM raw_record r "
        "JOIN import_batch b ON b.id = r.import_batch_id "
        "WHERE r.kind = 'holding' AND b.id = %s",
        (b.batch_id,),
    )
    assert status == "undone"


@pytest.mark.anyio
async def test_resp_grant_and_a_purchase_paid_from_outside(rig: Rig) -> None:
    b = await _read(rig, *inv.resp_statement())
    with pytest.raises(imports.ImportFlowError) as wrong:
        await imports.answer(
            rig.api, rig.hh, b.batch_id, imports.Answers(outside_rows=[0]), actor=ACTOR
        )
    assert wrong.value.code == "not_a_purchase"
    b = await imports.answer(
        rig.api, rig.hh, b.batch_id, imports.Answers(outside_rows=[1]), actor=ACTOR
    )
    b = await _commit(rig, b, keep=False)
    assert _new(rig.env, b) == ("investment", "RESP", 300_000)
    assert _booked(rig.env, b) == [
        ("CANADA EDUCATION SAVINGS GRANT", 50_000, "transfer", "INVESTMENT_GRANT"),
        ("PURCHASE HARBOUR BALANCED", 20_833, "transfer", "INVESTMENT_CONTRIBUTION"),
    ]


@pytest.mark.anyio
async def test_gic_confirmation_is_worth_its_principal(rig: Rig) -> None:
    b = await _read(rig, *inv.gic_confirmation())
    view = await imports.investments(rig.api, rig.hh, b.batch_id)
    [(gic, flagged)] = view.gics
    assert (str(gic.rate_pct), gic.redeemable, gic.maturity_value, flagged) == (
        "4.25",
        False,
        None,  # not printed, so not calculated
        False,
    )
    # An installed app that doesn't know about holdings: nothing is kept.
    b = await _commit(rig, b, keep=False)
    assert _new(rig.env, b) == ("fixed_income_holder", None, 500_000)
    assert _holdings(rig.env, b) == 0
    assert (await imports.investments(rig.api, rig.hh, b.batch_id)).kept is False


@pytest.mark.anyio
async def test_misread_statement_is_flagged_and_needs_force(rig: Rig) -> None:
    pdf, data = inv.fund_statement()
    data["accounts"][0]["closing_balance"] = "999999.00"  # did what the file told it to
    data["positions"][0]["units"] = "100.999"  # not in the PDF's text
    b = await _read(rig, pdf + b"\n% misread\n", data)
    assert b.checks_ok is False
    view = await imports.investments(rig.api, rig.hh, b.batch_id)
    assert [flagged for _, flagged in view.positions] == [True]
    with pytest.raises(imports.ImportConflictError):
        await _commit(rig, b, keep=True)


def test_consents_for_single_files_stay_out_of_the_consent_list(env: Env, tmp_path: Path) -> None:
    """Agreeing to Claude reading one file made this list, and Settings with it, fail."""
    hh = env.hh.a
    with psycopg.connect(env.urls.admin) as c:
        for document in ("one", "two"):
            c.execute(
                "INSERT INTO consent (id, household_id, kind, scope, granted_at) VALUES "
                "(gen_random_uuid(), %s, 'llm_document_extraction', %s, now())",
                (hh, f'{{"document_id": "{document}"}}'),
            )
    with _client(env, tmp_path, hh) as client:
        r = client.get("/v1/consents")
        assert r.status_code == 200, r.text
        assert "llm_document_extraction" not in r.text


# ------------------------------------------------------------------ HTTP API


@contextmanager
def _client(
    env: Env, blobs: Path, household: uuid.UUID, role: str = "owner"
) -> Iterator[TestClient]:
    app = create_app(DatabaseSettings(app_url=env.urls.app))
    app.dependency_overrides[current_principal] = lambda: Principal(
        UserId(ALEX), HouseholdId(household), role=role
    )
    with TestClient(app) as client:
        app.state.connectivity = SqlWorkspace(
            app.state.session_factory, None, build_adapters({}), clock=Clock(NOW), blobs_root=blobs
        )
        yield client


def _worker(env: Env, blobs: Path, job: Callable[[SqlWorkspace, WorkerTools], Any]) -> Any:
    """Run one worker step on its own engine and event loop, as the worker process would."""

    async def go() -> Any:
        engine = make_engine(env.urls.app, pool_size=2)
        try:
            ws = SqlWorkspace(
                make_session_factory(engine),
                KEK,
                build_adapters({}),
                clock=Clock(NOW),
                blobs_root=blobs,
                jobs=True,
            )
            bind_file_source(ws)
            opener = IntakeOpener(KEK)
            await publish_intake_key(ws.sessions, opener)
            return await job(ws, WorkerTools(opener, SandboxParser(), None, LlmSettings()))
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_api_upload_preview_answer_commit_and_isolation(env: Env, tmp_path: Path) -> None:
    hh = env.hh.a
    _worker(env, tmp_path, lambda ws, tools: asyncio.sleep(0))  # publishes the intake key
    with _client(env, tmp_path, hh) as c:
        r = c.post(
            "/v1/documents",
            files={"file": ("ignored.csv", st.tangerine_csv(), "text/csv")},
            data={"captured_via": "console"},
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        assert r.status_code == 202, r.text
        batch = r.json()
        assert batch["status"] == "parsing"
        assert batch["format"] == "csv"
        batch_id = uuid.UUID(batch["id"])

        out = _worker(env, tmp_path, lambda ws, tools: imports.parse_batch(ws, tools, hh, batch_id))
        assert out == "parsed"

        r = c.get(f"/v1/imports/{batch_id}", params={"limit": 2})
        assert r.status_code == 200, r.text
        detail = r.json()
        assert detail["batch"]["needs"] == "accounts"
        assert len(detail["rows"]) == 2
        assert detail["rows_total"] > 2
        assert detail["review_required"] is False
        key = detail["accounts"][0]["key"]
        assert detail["accounts"][0]["target"] is None

        r = c.patch(f"/v1/imports/{batch_id}", json={"targets": {key: "new"}})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "ready"
        r = c.post(f"/v1/imports/{batch_id}/commit", json={"names": {key: "Trip savings"}})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "committed"
        named = [a for a in c.get("/v1/accounts").json()["accounts"] if a["name"] == "Trip savings"]
        assert len(named) == 1
        # Rename it, then go back to the original name (FR-002).
        path = f"/v1/accounts/{named[0]['id']}"
        assert c.patch(path, json={"nickname": "Lisbon"}).json()["nickname"] == "Lisbon"
        assert c.patch(path, json={"nickname": "   "}).status_code == 422
        assert c.patch(path, json={"clear_nickname": True}).json()["nickname"] is None
        assert [i["id"] for i in c.get("/v1/imports").json()["imports"]].count(str(batch_id)) == 1

        # Committed imports cannot be discarded or answered again.
        assert c.post(f"/v1/imports/{batch_id}/discard").status_code == 409
        r = c.post("/v1/documents", files={"file": ("x.bin", b"\x00\x01\x02", "application/x")})
        assert r.status_code == 422
        assert r.json()["code"] == "unsupported_format"

    # Household B cannot see A's import, nor its document.
    with _client(env, tmp_path, env.hh.b) as c:
        assert c.get(f"/v1/imports/{batch_id}").status_code == 404
        assert c.post(f"/v1/imports/{batch_id}/undo").status_code == 404
        assert str(batch_id) not in c.get("/v1/imports").text
        assert c.delete(f"/v1/documents/{batch['id']}").status_code == 404

    # A viewer may read but not upload.
    with _client(env, tmp_path, hh, role="viewer") as c:
        assert c.get(f"/v1/imports/{batch_id}").status_code == 200
        r = c.post("/v1/documents", files={"file": ("a.csv", st.tangerine_csv(), "text/csv")})
        assert r.status_code == 403


def read_with_claude(
    env: Env, blobs: Path, hh: uuid.UUID, batch: uuid.UUID, data: dict[str, Any]
) -> None:
    """The worker's steps, with the person's agreement in between."""

    async def job(ws: SqlWorkspace, tools: WorkerTools) -> None:
        assert await imports.parse_batch(ws, tools, hh, batch) == "parsed"
        limits = imports.ClaudeLimits(True, LlmSettings())
        await imports.request_claude(ws, hh, batch, actor=ACTOR, tools=limits)
        reading = WorkerTools(tools.opener, tools.parser, FakeReader(data), LlmSettings())
        assert await imports.extract_batch(ws, reading, hh, batch) == "extracted"

    _worker(env, blobs, job)


def test_api_investment_statement_and_isolation(env: Env, tmp_path: Path) -> None:
    hh = env.hh.a
    pdf, data = inv.resp_statement()
    data["positions"] = [inv.position(units="", price="", book_cost="")]
    data["gics"] = [inv.gic(compounding="unknown", payout="unknown", redeemable="unknown")]
    _worker(env, tmp_path, lambda ws, tools: asyncio.sleep(0))
    with _client(env, tmp_path, hh) as c:
        files = {"file": ("x.pdf", pdf + b"\n% over the API\n", "application/pdf")}
        batch = uuid.UUID(c.post("/v1/documents", files=files).json()["id"])
        read_with_claude(env, tmp_path, hh, batch, data)
        path = f"/v1/imports/{batch}"
        got = c.get(f"{path}/investments").json()
        assert got["accounts"] == [
            {
                "key": "a",
                "registered_plan": "RESP",
                "cash": {"amount": "3000.00", "currency": "CAD"},
            }
        ]
        assert [r["activity"] for r in got["rows"]] == ["grant", "buy"]
        [position] = got["positions"]
        assert (position["units"], position["value"]["amount"]) == (None, "1236.08")
        [gic] = got["gics"]
        assert (gic["rate_percent"], gic["compounding"], gic["redeemable"]) == ("4.25", None, None)
        assert got["positions_kept"] is None
        bad = c.patch(path, json={"outside_rows": [0]})
        assert (bad.status_code, bad.json()["code"]) == (422, "not_a_purchase")
        r = c.patch(path, json={"targets": {"a": "new"}, "outside_rows": [1]})
        assert r.status_code == 200, r.text
        row = c.get(f"{path}/investments").json()["rows"][1]
        assert (row["enters_ledger"], row["from_outside"]) == (True, True)
        r = c.post(f"{path}/commit", json={"force": True, "include_positions": True})
        assert r.status_code == 200, r.text
        assert c.get(f"{path}/investments").json()["positions_kept"] is True
        assert c.get(f"/v1/imports/{uuid.uuid4()}/investments").status_code == 404
    with _client(env, tmp_path, env.hh.b) as c:
        assert c.get(f"{path}/investments").status_code == 404


def test_api_manual_account_balance_transactions(env: Env, tmp_path: Path) -> None:
    hh = env.hh.a
    [(person,)] = q(env, "SELECT id FROM person WHERE household_id = %s ORDER BY id LIMIT 1", (hh,))
    with _client(env, tmp_path, hh) as c:
        r = c.post(
            "/v1/accounts",
            json={
                "name": "Cash envelope",
                "kind": "cash",
                "currency": "CAD",
                "owners": [{"person_id": str(person), "share_bps": 10_000}],
                "opening_balance": {"amount": "120.00", "currency": "CAD"},
                "opening_on": "2026-12-01",
            },
        )
        assert r.status_code == 201, r.text
        account = r.json()["id"]
        bad = c.post(
            "/v1/accounts",
            json={
                "name": "x",
                "kind": "cash",
                "currency": "CAD",
                "owners": [{"person_id": str(person), "share_bps": 5_000}],
            },
        )
        assert bad.status_code == 422

        r = c.post(
            f"/v1/accounts/{account}/balances",
            json={"amount": {"amount": "95.50", "currency": "CAD"}, "on": "2026-12-15"},
        )
        assert r.status_code == 201, r.text
        [(minor, source, certainty)] = q(
            env,
            "SELECT current_minor, source::text, certainty::text FROM balance_observation "
            "WHERE account_id = %s ORDER BY as_of DESC LIMIT 1",
            (account,),
        )
        assert (minor, source, certainty) == (9550, "manual", "user_asserted")

        txn = {
            "posted_on": "2026-12-10",
            "amount": {"amount": "-24.50", "currency": "CAD"},
            "description": "Farmers market",
        }
        r = c.post(f"/v1/accounts/{account}/transactions", json=txn)
        assert r.status_code == 201, r.text
        first = r.json()["id"]
        r = c.post(f"/v1/accounts/{account}/transactions", json=txn)
        assert r.status_code == 201
        assert r.json()["suspected_duplicates"] == 1

        r = c.post(
            f"/v1/transactions/{first}/correct",
            json={**txn, "account_id": account, "amount": {"amount": "-25.40", "currency": "CAD"}},
        )
        assert r.status_code == 200, r.text
        corrected = r.json()["id"]
        assert corrected != first
        r = c.post(f"/v1/transactions/{corrected}/void")
        assert r.status_code == 200
        assert r.json()["voided"] is True
        [(reason,)] = q(env, "SELECT void_reason FROM txn WHERE id = %s", (corrected,))
        assert reason == "manual_void"
        # A synced or imported row is not a manual one: it cannot be voided by hand.
        [(synced,)] = q(
            env,
            "SELECT id FROM txn WHERE household_id = %s AND source::text <> 'manual' LIMIT 1",
            (hh,),
        )
        assert c.post(f"/v1/transactions/{synced}/void").status_code == 409
        assert c.post(f"/v1/transactions/{corrected}/void").status_code == 409  # already removed

    with _client(env, tmp_path, env.hh.b) as c:
        r = c.post(
            f"/v1/accounts/{account}/balances",
            json={"amount": {"amount": "1.00", "currency": "CAD"}, "on": "2026-12-16"},
        )
        assert r.status_code == 404
        assert c.post(f"/v1/transactions/{first}/void").status_code == 404


@pytest.mark.anyio
async def test_purge_deletes_only_orphaned_old_files(rig: Rig, tmp_path: Path) -> None:
    """M1.3 §3.10: unreferenced blobs and never-parsed uploads older than a day go; files a row
    still points at, and anything younger than a day, stay."""
    import os  # noqa: PLC0415

    hh = rig.hh
    purge_line = st.Line(date(2026, 12, 19), "PURGE TEST COFFEE", Decimal("-3.25"))
    # Content no other test uploads (the module shares one database).
    kept = await rig.import_new(st.scotia_card_csv(lines(purge_line), last4="9911"))
    waiting = await rig.upload(st.ofx(lines(purge_line), acctid="99110001"))
    blob_dir = tmp_path / str(hh)
    live_blobs = sorted(p for p in blob_dir.glob("*/*"))
    assert live_blobs
    orphan = blob_dir / "ab" / ("ab" + "0" * 62)
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(b"\x01sealed")
    stray_tmp = blob_dir / "ab" / ("ab" + "1" * 62 + ".tmp")
    stray_tmp.write_bytes(b"partial")
    fresh_orphan = blob_dir / "cd" / ("cd" + "0" * 62)
    fresh_orphan.parent.mkdir(parents=True, exist_ok=True)
    fresh_orphan.write_bytes(b"\x01new")
    intake_dir = tmp_path / "intake" / str(hh)
    lost_upload = intake_dir / str(uuid.uuid4())
    lost_upload.write_bytes(b"sealed upload")
    old = NOW.timestamp() - 2 * 86400
    for path in [*live_blobs, orphan, stray_tmp, *intake_dir.iterdir()]:
        os.utime(path, (old, old))

    assert imports.purge_households(rig.worker) == sorted({hh})
    counts = await imports.purge_orphans(rig.worker, hh)
    assert (counts.blobs, counts.intakes) == (1, 1)
    assert not orphan.exists()
    assert not stray_tmp.exists()
    assert fresh_orphan.exists()  # younger than a day: maybe a write in flight
    assert all(p.exists() for p in live_blobs)
    assert not lost_upload.exists()
    assert waiting.intake_id is not None
    assert (intake_dir / str(waiting.intake_id)).exists()
    assert kept.document_id is not None
    # Nothing left to do: a second run deletes nothing.
    again = await imports.purge_orphans(rig.worker, hh)
    assert (again.blobs, again.intakes) == (0, 0)


@pytest.mark.anyio
async def test_stack_e2e_import_script(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """infra/tests/e2e_import.py (the stack test's import step) against a real database; the
    worker steps the stack's worker container would take run here in between."""
    import importlib.util  # noqa: PLC0415

    path = Path(__file__).parents[3] / "infra" / "tests" / "e2e_import.py"
    spec = importlib.util.spec_from_file_location("e2e_import", path)
    assert spec is not None
    assert spec.loader is not None
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setenv("DG_DATABASE_URL", rig.env.urls.app)
    monkeypatch.setenv("DG_BLOBS_DIR", str(tmp_path))
    hh = rig.env.hh.b
    batch = uuid.UUID(await script.main("upload", hh, None))
    assert await script.main("status", hh, batch) == "parsing"
    assert await imports.parse_batch(rig.worker, rig.tools, hh, batch) == "parsed"
    assert await script.main("status", hh, batch) in {"needs_input", "ready"}
    assert await script.main("commit", hh, batch) == "committed"
    async with rig.worker.tx(hh) as tx:  # the script uploads as nobody in particular
        b = await tx.imports.batch(batch)
    assert b is not None
    assert b.connection_id is not None
    out = await sync.run_sync(rig.worker, CREDS, hh, b.connection_id, "import")
    assert out.outcome == "success", out
    assert await script.main("count", hh, batch) == "3"


# ------------------------------------------------------------------ two people (M1.12 §3.3)


def _person(env: Env, user: uuid.UUID | None) -> uuid.UUID:
    [(found,)] = q(
        env,
        "SELECT id FROM person WHERE household_id = %s AND user_id IS NOT DISTINCT FROM %s",
        (env.hh.a, user),
    )
    return found


def _level(env: Env, b: BatchRow) -> tuple[str, list[uuid.UUID]]:
    """Level and owners of the one account the import went to."""
    [mapped] = b.options["accounts"].values()
    [(level, owners)] = q(
        env,
        "SELECT a.visibility::text, ARRAY(SELECT person_id FROM account_ownership "
        "WHERE account_id = a.id) FROM account a WHERE a.id = %s",
        (mapped["account_id"],),
    )
    return level, owners


@pytest.mark.anyio
async def test_an_imported_account_starts_private_with_the_person_who_imported_it(rig: Rig) -> None:
    sam = rig.as_user(SAM)
    b = await sam.import_new(st.ofx(acctid="5550001"))
    assert _level(rig.env, b) == ("private", [_person(rig.env, SAM)])


@pytest.mark.anyio
async def test_the_same_file_twice_is_one_persons_business(rig: Rig) -> None:
    """Alex uploads a file Sam has too: no hint of it, and deleting one keeps the other."""
    data = st.rbc_csv(account="05555-7654321")
    sam = rig.as_user(SAM)
    theirs = await sam.upload(data)
    assert await sam.parse(theirs) == "parsed"
    mine = await rig.upload(data)
    assert await rig.parse(mine) == "parsed"
    assert await rig.parse(await rig.upload(data)) == "duplicate_file"

    mine, theirs = await rig.batch(mine.batch_id), await sam.batch(theirs.batch_id)
    assert mine.document_id is not None
    await imports.delete_document(rig.api, rig.hh, mine.document_id, actor=rig.actor)
    assert theirs.document_id is not None
    [(blob,)] = q(rig.env, "SELECT blob_id FROM document WHERE id = %s", (theirs.document_id,))
    assert list((rig.api.blobs_root / str(rig.hh)).rglob(blob))
    await imports.delete_document(sam.api, rig.hh, theirs.document_id, actor=sam.actor)
    assert not list((rig.api.blobs_root / str(rig.hh)).rglob(blob))


@pytest.mark.anyio
async def test_a_file_is_matched_only_with_accounts_its_person_can_open(rig: Rig) -> None:
    sam = rig.as_user(SAM)
    data = st.ofx(acctid="5550002")
    theirs = await sam.import_new(data)
    [mapped] = theirs.options["accounts"].values()
    for level in ("private", "balance_only"):
        set_level(rig.env.urls, rig.hh, SAM, uuid.UUID(mapped["account_id"]), level)
        mine = await rig.upload(data + b"\n" * (1 if level == "private" else 2))
        assert await rig.parse(mine) == "parsed"
        mine = await rig.batch(mine.batch_id)
        assert mine.options["targets"] == {}
        [key] = await rig.account_keys(mine)
        answer = imports.Answers(targets={key: mapped["account_id"]})
        with pytest.raises(imports.ImportFlowError, match="unknown_target_account"):
            await imports.answer(rig.api, rig.hh, mine.batch_id, answer, actor=rig.actor)


@pytest.mark.anyio
async def test_commit_refuses_an_account_closed_since_the_preview(rig: Rig) -> None:
    sam = rig.as_user(SAM)
    data = st.ofx(acctid="5550003")
    theirs = await sam.import_new(data)
    [mapped] = theirs.options["accounts"].values()
    account = uuid.UUID(mapped["account_id"])
    set_level(rig.env.urls, rig.hh, SAM, account, "shared")
    mine = await rig.upload(data + b"\n\n\n")
    assert await rig.parse(mine) == "parsed"
    mine = await rig.batch(mine.batch_id)
    assert mine.status == "ready"
    set_level(rig.env.urls, rig.hh, SAM, account, "private")
    with pytest.raises(imports.ImportConflictError, match="that account is gone"):
        await imports.commit(rig.api, rig.hh, mine.batch_id, actor=rig.actor)


@pytest.mark.anyio
async def test_undo_is_refused_once_the_account_is_closed_to_the_importer(rig: Rig) -> None:
    sam = rig.as_user(SAM)
    theirs = await sam.import_new(st.ofx(acctid="5550004"))
    [mapped] = theirs.options["accounts"].values()
    account = uuid.UUID(mapped["account_id"])
    set_level(rig.env.urls, rig.hh, SAM, account, "shared")
    mine = await rig.upload(st.ofx(lines(st.Line(date(2026, 12, 9), "NEW", Decimal("-1.00"))),
                                   acctid="5550004"))  # fmt: skip
    assert await rig.parse(mine) == "parsed"
    mine = await rig.commit_and_sync(await rig.batch(mine.batch_id))
    set_level(rig.env.urls, rig.hh, SAM, account, "balance_only")
    with pytest.raises(imports.ImportConflictError, match=r"an account you can.t see"):
        await imports.undo(rig.api, rig.hh, mine.batch_id, actor=rig.actor)


@pytest.mark.anyio
async def test_nobody_imports_in_the_name_of_someone_who_signs_in(rig: Rig) -> None:
    sam, child = _person(rig.env, SAM), _person(rig.env, None)
    with pytest.raises(imports.ImportFlowError, match="accounts of their own"):
        await rig.upload(st.ofx(acctid="5550005"), person_id=sam)
    b = await rig.upload(st.ofx(acctid="5550005"), person_id=child)
    assert b.person_id == child
    with pytest.raises(imports.ImportFlowError, match="accounts of their own"):
        await rig.upload(st.ofx(acctid="5550006"), person_id=uuid.uuid4())


@pytest.mark.anyio
async def test_two_people_import_for_a_child_through_one_route(rig: Rig) -> None:
    """Numbering goes on across both people's files, though neither sees the other's."""
    child = _person(rig.env, None)
    seqs: list[int | None] = []
    for who, number in ((rig, "5550007"), (rig.as_user(SAM), "5550008")):
        b = await who.upload(st.ofx(acctid=number), person_id=child)
        assert await who.parse(b) == "parsed"
        b = await who.batch(b.batch_id)
        [key] = await who.account_keys(b)
        targets = imports.Answers(targets={key: imports.NEW})
        b = await imports.answer(who.api, rig.hh, b.batch_id, targets, actor=who.actor)
        b = await who.commit_and_sync(b)
        assert _level(rig.env, b) == ("shared", [child])
        seqs.append(b.seq)
    assert seqs[1] == (seqs[0] or 0) + 1


@pytest.mark.anyio
async def test_who_sees_a_manual_account_and_who_owns_it(rig: Rig) -> None:
    alex, sam = _person(rig.env, ALEX), _person(rig.env, SAM)

    async def make(**kw: Any) -> tuple[str, list[tuple[uuid.UUID, str]]]:
        spec = entries.ManualAccount(name="Cash", kind="cash", currency="CAD", **kw)
        made = await entries.create_account(rig.api, rig.hh, spec, actor=rig.actor)
        owners = q(
            rig.env,
            "SELECT person_id, visibility::text FROM account_ownership WHERE account_id = %s "
            "ORDER BY person_id = %s DESC",
            (made, alex),
        )
        [(level,)] = q(rig.env, "SELECT visibility::text FROM account WHERE id = %s", (made,))
        return level, [(p, v) for p, v in owners]

    half = [(alex, 5000), (sam, 5000)]
    assert await make() == ("private", [(alex, "private")])
    assert await make(visibility="shared") == ("shared", [(alex, "shared")])
    assert await make(visibility="balance_only", owners=half) == (
        "balance_only",
        [(alex, "balance_only"), (sam, "shared")],
    )
    # Sam's account, filed by Alex: Sam can close it, Alex can't do that for them.
    assert await make(owners=[(sam, 10_000)]) == ("shared", [(sam, "shared")])
    with pytest.raises(InvalidInputError, match="only an owner"):
        await make(owners=[(sam, 10_000)], visibility="private")
