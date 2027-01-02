"""Statement imports: upload, preview, answers, commit, undo (docs/specs/M1.2.md §3.1-§3.8).

API side (no key-encryption key): `upload`, `answer`, `commit`, `undo`, `discard`,
`request_claude`, `delete_document`. Worker side (holds the KEK): `parse_batch`,
`extract_batch`, `read_batches` (the file adapter's source).

Nothing reaches the ledger before `commit`; a commit only records the person's answers, links
the accounts and queues a `sync_connection(trigger='import')`, so files go through the same M1.1
pipeline as every provider (raw records, projection, dedupe, quality, outbox, /v1/sync).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from itertools import chain, count
from typing import Any
from uuid import UUID

from dollarguru.contexts.connectivity.application import import_investments as investing
from dollarguru.contexts.connectivity.application.import_ports import (
    OPEN_STATUSES,
    BatchRow,
    ImportJobWorkspace,
    ImportTx,
    ImportWorkspace,
    WorkerTools,
)
from dollarguru.contexts.connectivity.domain.adapter import AccountSeen, FetchPage, RawItem
from dollarguru.contexts.connectivity.domain.importers.csvfile import ColumnMapping
from dollarguru.contexts.connectivity.domain.importers.detect import sniff_format
from dollarguru.contexts.connectivity.domain.importers.model import (
    ParsedAccount,
    ParsedRow,
    ParsedStatement,
    ParseResult,
    StatementError,
    currency,
    identity_basis,
)
from dollarguru.contexts.connectivity.domain.importers.serialize import (
    redact,
    require_redacted,
    result_from_json,
    statement_from_json,
    statement_to_json,
)
from dollarguru.contexts.documents.application.extraction import (
    BudgetExhausted,
    DraftRow,
    StatementDraft,
    check_budget,
    record,
)
from dollarguru.contexts.documents.application.ports import NewDocument, NewExtraction
from dollarguru.contexts.ledger.application import accounts as ledger_accounts
from dollarguru.contexts.ledger.application.events import TRANSACTIONS_CHANGED, changed_payload
from dollarguru.contexts.platform.application.audit import AuditEntry
from dollarguru.contexts.platform.application.audit import record as audit
from dollarguru.contexts.platform.application.keys import (
    HouseholdCipher,
    KeyPurpose,
    intake_seal,
    row_aad,
)
from dollarguru.core.errors import MoneyError
from dollarguru.core.money import Money
from dollarguru.engines import account_match, date_formats, investment_flows, statement_checks
from dollarguru.engines.investment_flows import Activity

MAX_PREVIEW_ROWS = 5000
NEW = "new"  # target: create a new ledger account for this file account

# Parser account hints → (ledger account kind, subtype).
_KINDS: Mapping[str, tuple[str, str | None]] = {
    "chequing": ("depository", "chequing"),
    "savings": ("depository", "savings"),
    "credit_card": ("credit_card", None),
    "line_of_credit": ("line_of_credit", None),
    "loan": ("loan", None),
    "mortgage": ("mortgage", None),
    "investment": ("investment", None),
    "fixed_income_holder": ("fixed_income_holder", None),
    "other": ("other_asset", None),
}


class ImportFlowError(Exception):
    code = "invalid_input"
    status = 422

    def __init__(self, code: str | None = None, message: str = "") -> None:
        super().__init__(message or code or self.code)
        if code:
            self.code = code


class ImportNotFoundError(ImportFlowError):
    code = "not_found"
    status = 404


class ImportConflictError(ImportFlowError):
    code = "conflict"
    status = 409


class ImportUnavailableError(ImportFlowError):
    code = "imports_unavailable"
    status = 503


def intake_aad(household_id: UUID, intake_id: UUID) -> bytes:
    return row_aad("intake", household_id, intake_id)


def ledger_kind(hint: str | None) -> tuple[str, str | None]:
    return _KINDS.get(hint or "", ("depository", None))


def _digits(number: str) -> str:
    return re.sub(r"\D", "", number)


def number_hash(cipher: HouseholdCipher, number: str) -> str:
    """Keyed hash of a full account number (digits only): `hmac:<64 hex>`."""
    return cipher.hash(f"account-number|{_digits(number)}".encode())


def _hex(hashed: str) -> str:
    return hashed.removeprefix("hmac:")


async def _audit(tx: ImportTx, actor: str, action: str, target: UUID, **meta: str) -> None:
    await audit(tx.audit, AuditEntry(actor, action, "import_batch", str(target), meta=meta))


async def _batch(tx: ImportTx, batch_id: UUID, *, lock: bool = True) -> BatchRow:
    found = await tx.imports.batch(batch_id, lock=lock)
    if found is None:
        raise ImportNotFoundError("not_found", "no such import")
    return found


# ================================================================== API side


async def upload(
    ws: ImportWorkspace,
    household_id: UUID,
    data: bytes,
    *,
    actor: str,
    captured_via: str = "upload",
    person_id: UUID | None = None,
    account_hint: UUID | None = None,
) -> BatchRow:
    """Seal the file to the worker's intake key, record a batch and queue its parse."""
    try:
        fmt = sniff_format(data)
    except StatementError as exc:
        raise ImportFlowError(exc.code) from exc
    now = ws.clock.now()
    async with ws.tx(household_id) as tx:
        person_id = await _imports_for(tx, person_id)
        key = await tx.imports.intake_key()
        if key is None:
            # The worker publishes its key at startup: none yet means no worker has ever run.
            raise ImportUnavailableError("imports_unavailable", "the import worker is not ready")
        version, public_key = key
        batch_id, intake_id = ws.ids.new(), ws.ids.new()
        sealed = bytes([version]) + intake_seal(
            public_key, data, intake_aad(household_id, intake_id)
        )
        options: dict[str, Any] = {}
        if account_hint is not None:
            options["account_hint"] = str(account_hint)
        batch = BatchRow(
            batch_id=batch_id,
            status="parsing",
            format=fmt,
            captured_via=captured_via,
            created_by=actor,
            created_at=now,
            updated_at=now,
            intake_id=intake_id,
            person_id=person_id,
            options=options,
        )
        ws.intake.put(household_id, intake_id, sealed)
        try:
            await tx.imports.insert_batch(batch)
            await tx.jobs.parse_import(household_id, batch_id)
            await _audit(tx, actor, "import.upload", batch_id, format=fmt, bytes=str(len(data)))
        except BaseException:
            ws.intake.delete(household_id, intake_id)
            raise
    return batch


async def _imports_for(tx: ImportTx, person_id: UUID | None) -> UUID | None:
    """Whose accounts a file holds: the uploader's own, or those of someone without a login.
    An account filed under another person's login would be one its importer can't open."""
    if person_id is None:
        return await tx.imports.me()
    if not await tx.imports.may_import_for(person_id):
        raise ImportFlowError("not_your_login", "only they can add accounts of their own")
    return person_id


@dataclass(frozen=True, slots=True)
class Answers:
    date_format: str | None = None
    mapping: Mapping[str, Any] | None = None
    save_mapping: bool = False
    currency: str | None = None
    targets: Mapping[str, str] | None = None  # account key → ledger account id or "new"
    # Every purchase that was paid from outside the account (replaces the earlier choice).
    outside_rows: Sequence[int] | None = None
    institution_id: UUID | None = None
    person_id: UUID | None = None


async def answer(
    ws: ImportWorkspace, household_id: UUID, batch_id: UUID, answers: Answers, *, actor: str
) -> BatchRow:
    """Apply the person's answers. A new date format or column mapping re-parses the file."""
    async with ws.tx(household_id) as tx:
        b = await _batch(tx, batch_id)
        if b.status not in ("needs_input", "ready"):
            raise ImportConflictError("not_editable", f"an import that is {b.status}")
        options = dict(b.options)
        reparse = False
        if answers.date_format is not None:
            if answers.date_format not in {f.code for f in date_formats.FORMATS}:
                raise ImportFlowError("bad_date_format")
            options["date_format"], reparse = answers.date_format, True
        if answers.currency is not None:
            currency(answers.currency)  # validates
            options["currency"], reparse = answers.currency.upper(), True
        if answers.mapping is not None:
            try:
                mapping = ColumnMapping.from_json(answers.mapping).to_json()
            except (KeyError, TypeError, ValueError) as exc:
                raise ImportFlowError("bad_mapping") from exc
            options["mapping"], reparse = mapping, True
            if answers.save_mapping:
                signature = await _signature(tx, b)
                if signature is None:
                    raise ImportFlowError("no_signature", "this file has no column layout to save")
                await tx.imports.save_mapping(ws.ids.new(), signature, mapping, actor)
        if answers.targets is not None:
            options["targets"] = await _check_targets(tx, b, answers.targets)
        if answers.outside_rows is not None:
            options["outside_rows"] = await _check_outside(tx, b, answers.outside_rows)
        b = replace(
            b,
            options=options,
            updated_at=ws.clock.now(),
            institution_id=answers.institution_id or b.institution_id,
            person_id=await _imports_for(tx, answers.person_id or b.person_id),
        )
        if reparse:
            b = replace(b, status="parsing", needs=None, error_code=None)
            await tx.jobs.parse_import(household_id, batch_id)
        else:
            b = replace(b, **_readiness(b, await _statement(tx, b)))
        await tx.imports.save_batch(b)
        await _audit(tx, actor, "import.answer", batch_id, reparse=str(reparse).lower())
    return b


async def _signature(tx: ImportTx, b: BatchRow) -> str | None:
    ext = await tx.documents.extraction(b.extraction_id) if b.extraction_id else None
    if ext is None or ext.result is None:
        return None
    sig = ext.result.get("signature")
    return sig if isinstance(sig, str) else None


async def _check_targets(tx: ImportTx, b: BatchRow, targets: Mapping[str, str]) -> dict[str, str]:
    statement = await _statement(tx, b)
    if statement is None:
        raise ImportConflictError("not_ready", "the file has not been read yet")
    keys = {a.key for a in statement.accounts}
    merged = dict(b.options.get("targets") or {})
    existing = {str(a[0]) for a in await tx.ledger.accounts_for_matching(b.person_id)}
    for key, target in targets.items():
        if key not in keys:
            raise ImportFlowError("unknown_account_key")
        if target != NEW and target not in existing:
            raise ImportFlowError("unknown_target_account")
        merged[key] = target
    return merged


async def _check_outside(tx: ImportTx, b: BatchRow, rows: Sequence[int]) -> list[int]:
    statement = await _statement(tx, b)
    if statement is None:
        raise ImportConflictError("not_ready", "the file has not been read yet")
    buys = {i for i, r in enumerate(statement.rows) if r.activity == Activity.BUY.value}
    if not buys.issuperset(rows):
        raise ImportFlowError("not_a_purchase", "only a purchase can be paid from outside")
    return sorted(set(rows))


async def _statement(tx: ImportTx, b: BatchRow) -> ParsedStatement | None:
    if b.extraction_id is None:
        return None
    ext = await tx.documents.extraction(b.extraction_id)
    if ext is None or ext.result is None or ext.result.get("statement") is None:
        return None
    return statement_from_json(ext.result["statement"])


def _readiness(b: BatchRow, statement: ParsedStatement | None) -> dict[str, Any]:
    if statement is None:
        return {"status": "needs_input", "needs": b.needs}
    targets = b.options.get("targets") or {}
    if all(a.key in targets for a in statement.accounts):
        return {"status": "ready", "needs": None}
    return {"status": "needs_input", "needs": "accounts"}


async def commit(
    ws: ImportWorkspace,
    household_id: UUID,
    batch_id: UUID,
    *,
    actor: str,
    force: bool = False,
    names: Mapping[str, str] | None = None,
    include_positions: bool = False,
) -> BatchRow:
    """`names`: what the person calls the new accounts (file account key → name).
    `include_positions`: keep the positions and GIC terms, which the person has seen."""
    now = ws.clock.now()
    async with ws.tx(household_id) as tx:
        b = await _batch(tx, batch_id)
        if b.status != "ready":
            raise ImportConflictError("not_ready", f"an import that is {b.status}")
        if b.checks_ok is False and not force:
            raise ImportConflictError("checks_failed", "a statement check failed")
        statement = await _statement(tx, b)
        if statement is None:  # pragma: no cover - a ready batch always has one
            raise ImportConflictError("not_ready")
        chosen = _check_names(b, statement, names or {})
        connection_id = await _file_connection(ws, tx, b)
        mapped = await _link_accounts(ws, tx, b, statement, connection_id, chosen)
        seq = await tx.imports.next_seq(connection_id)
        options = dict(b.options)
        options["accounts"] = mapped
        options["include_positions"] = include_positions and bool(
            statement.positions or statement.gics
        )
        b = replace(
            b,
            status="committed",
            connection_id=connection_id,
            seq=seq,
            committed_at=now,
            committed_by=actor,
            updated_at=now,
            options=options,
        )
        await tx.imports.save_batch(b)
        if b.extraction_id is not None:
            await tx.documents.decide(b.extraction_id, "confirmed", actor, now)
        await tx.jobs.sync(household_id, connection_id, "import")
        await _audit(tx, actor, "import.commit", batch_id, forced=str(force).lower())
    return b


async def _file_connection(ws: ImportWorkspace, tx: ImportTx, b: BatchRow) -> UUID:
    found = await tx.imports.file_connection(b.institution_id, b.person_id)
    if found is not None:
        return found
    conn = ws.ids.new()
    await tx.imports.create_file_connection(conn, b.institution_id, b.person_id, "Statement import")
    return conn


def _check_names(
    b: BatchRow, statement: ParsedStatement, names: Mapping[str, str]
) -> dict[str, str]:
    targets = b.options.get("targets") or {}
    keys = {a.key for a in statement.accounts}
    out: dict[str, str] = {}
    for key, name in names.items():
        if key not in keys:
            raise ImportFlowError("unknown_account_key")
        if targets[key] != NEW:
            raise ImportFlowError("name_needs_new_account", "an import never renames an account")
        try:
            out[key] = ledger_accounts.clean_name(name)
        except ledger_accounts.InvalidInputError as exc:
            raise ImportFlowError("bad_name", str(exc)) from exc
    return out


async def _link_accounts(
    ws: ImportWorkspace,
    tx: ImportTx,
    b: BatchRow,
    statement: ParsedStatement,
    connection_id: UUID,
    names: Mapping[str, str],
) -> dict[str, dict[str, str]]:
    """Create the accounts the person asked for and link every file account to its target."""
    targets = b.options.get("targets") or {}
    # An account can be closed to this person between the preview and the commit.
    open_ = {str(a[0]) for a in await tx.ledger.accounts_for_matching(b.person_id)}
    if not {t for t in targets.values() if t != NEW} <= open_:
        raise ImportConflictError("unknown_target_account", "that account is gone; choose again")
    links = {link.external_account_id: link for link in await tx.store.links(connection_id)}
    out: dict[str, dict[str, str]] = {}
    institution = await tx.imports.institution_name(b.institution_id) if b.institution_id else None
    taken = {n for r in await tx.ledger.accounts() for n in (r.name, r.nickname) if n}
    taken.update(names.values())
    for a in statement.accounts:
        target = targets[a.key]
        if target == NEW:
            kind, subtype = ledger_kind(a.kind)
            account_id = ws.ids.new()
            name = names.get(a.key) or _new_account_name(a, institution, taken)
            taken.add(name)
            await ledger_accounts.create_linked_account(
                tx.ledger,
                ledger_accounts.NewAccount(
                    account_id=account_id,
                    name=name,
                    kind=kind,
                    subtype=subtype,
                    currency=a.currency,
                    jurisdiction="CA",
                    institution_id=b.institution_id,
                    owner_person_id=b.person_id,
                    registered_plan=a.registered_plan,
                ),
            )
        else:
            account_id = UUID(target)
        number = a.number if a.number and a.number.startswith("hmac:") else None
        external = _hex(number) if number else f"acct:{account_id}"
        link = links.get(external)
        if link is None:
            await tx.store.add_link(
                connection_id,
                external,
                account_id,
                mask=a.mask,
                name=a.name or _default_name(a, ledger_kind(a.kind)[0]),
                history_from=None,
            )
        elif link.account_id != account_id or link.unlinked_at is not None:
            await tx.store.relink(connection_id, external, account_id)
        if number:
            await tx.imports.set_link_number(connection_id, external, _hex(number))
        out[a.key] = {"external_account_id": external, "account_id": str(account_id)}
    return out


def _default_name(a: ParsedAccount, kind: str) -> str:
    label = {"depository": "Account", "credit_card": "Credit card"}.get(kind, "Account")
    return f"{label} ••{a.mask}" if a.mask else f"Imported {label.lower()}"


def _new_account_name(a: ParsedAccount, institution: str | None, taken: Set[str]) -> str:
    """A name that tells the new account apart from the ones already there. Most PDFs and CSVs
    carry no account name, and some no number, so fall back to "<bank> <type>", then count."""
    if a.name and a.name.strip():
        base = ledger_accounts.clean_name(a.name)
    else:
        kind = a.kind or "other"
        label = kind.replace("_", " ") if kind in _KINDS and kind != "other" else "account"
        base = f"{institution or 'Imported'} {label}"
        if a.mask:
            base = f"{base} ••{a.mask}"
    used = {t.casefold() for t in taken}
    candidates = [base]
    if a.mask and a.mask not in base:
        candidates.append(f"{base} ••{a.mask}")
    last = candidates[-1]
    numbered = (f"{last} {n}" for n in count(2))
    return next(c for c in chain(candidates, numbered) if c.casefold() not in used)


async def undo(ws: ImportWorkspace, household_id: UUID, batch_id: UUID, *, actor: str) -> BatchRow:
    """Void what the batch brought in, while none of it has been annotated (§3.1)."""
    now = ws.clock.now()
    async with ws.tx(household_id) as tx:
        b = await _batch(tx, batch_id)
        if b.status != "committed" or b.connection_id is None:
            raise ImportConflictError("not_committed", f"an import that is {b.status}")
        if b.connection_id in await tx.store.running():
            raise ImportConflictError("sync_running", "this import is being applied; try again")
        await tx.ledger.lock_ledger()
        if await tx.imports.out_of_sight(batch_id):
            raise ImportConflictError(
                "out_of_sight", "some of these transactions are in an account you can't see"
            )
        if await tx.imports.annotated_txns(batch_id):
            raise ImportConflictError(
                "annotated", "some of these transactions have notes or splits now"
            )
        voided = await tx.imports.void_batch(batch_id, now)
        b = replace(b, status="undone", undone_at=now, updated_at=now)
        counts = dict(b.counts)
        counts.update({"voided_txns": voided.txns, "voided_balances": voided.balances})
        b = replace(b, counts=counts)
        await tx.imports.save_batch(b)
        if voided.accounts:
            await tx.store.emit(
                TRANSACTIONS_CHANGED,
                min(voided.accounts),
                changed_payload(voided.accounts, voided.first_day, voided.last_day),
            )
        await _audit(tx, actor, "import.undo", batch_id, txns=str(voided.txns))
    return b


async def discard(
    ws: ImportWorkspace, household_id: UUID, batch_id: UUID, *, actor: str
) -> BatchRow:
    async with ws.tx(household_id) as tx:
        b = await _batch(tx, batch_id)
        if b.status not in OPEN_STATUSES:
            raise ImportConflictError("not_discardable", f"an import that is {b.status}")
        b = replace(b, status="discarded", updated_at=ws.clock.now())
        await tx.imports.save_batch(b)
        await _audit(tx, actor, "import.discard", batch_id)
    if b.intake_id is not None and b.document_id is None:
        ws.intake.delete(household_id, b.intake_id)
    return b


async def request_claude(
    ws: ImportWorkspace,
    household_id: UUID,
    batch_id: UUID,
    *,
    actor: str,
    tools: ClaudeLimits,
) -> BatchRow:
    """The person's per-file consent to send an unknown PDF to Claude (§3.8)."""
    now = ws.clock.now()
    async with ws.tx(household_id) as tx:
        b = await _batch(tx, batch_id)
        if b.status != "needs_input" or b.needs != "unknown_pdf" or b.document_id is None:
            raise ImportConflictError("not_unknown_pdf", "this file does not need Claude")
        if not tools.enabled:
            raise ImportUnavailableError("claude_unavailable", "Claude extraction is not set up")
        try:
            await check_budget(tx.documents, tools.settings, now)
        except BudgetExhausted as exc:
            raise ImportConflictError("cap_reached", "this month's Claude budget is used") from exc
        await tx.imports.grant_llm_consent(ws.ids.new(), b.person_id, b.document_id, now)
        b = replace(b, status="extracting", needs=None, error_code=None, updated_at=now)
        await tx.imports.save_batch(b)
        await tx.jobs.extract_import(household_id, batch_id)
        await _audit(tx, actor, "import.claude_consent", batch_id)
    return b


@dataclass(frozen=True, slots=True)
class ClaudeLimits:
    """What the API knows about Claude extraction: whether it is set up, and the cap."""

    enabled: bool
    settings: Any  # documents.application.extraction.LlmSettings


async def delete_document(
    ws: ImportWorkspace, household_id: UUID, document_id: UUID, *, actor: str
) -> int:
    """Delete the stored file. Committed transactions stay (their raw records carry them)."""
    now = ws.clock.now()
    async with ws.tx(household_id) as tx:
        doc = await tx.documents.document(document_id)
        if doc is None:
            raise ImportNotFoundError("not_found", "no such document")
        blob_id = await tx.documents.mark_deleted(document_id, now)
        discarded = 0
        for b in await tx.imports.batches_of(document_id):
            if b.status in OPEN_STATUSES:
                await tx.imports.save_batch(replace(b, status="discarded", updated_at=now))
                discarded += 1
        await audit(
            tx.audit, AuditEntry(actor, "document.delete", "document", str(document_id), meta={})
        )
    if blob_id is not None:
        ws.blobs.delete(household_id, blob_id)
    return discarded


@dataclass(frozen=True, slots=True)
class Preview:
    batch: BatchRow
    statement: ParsedStatement | None
    needs: Mapping[str, Any]
    checks: Mapping[str, Any]
    extractor: str | None
    review_required: bool


async def preview(ws: ImportWorkspace, household_id: UUID, batch_id: UUID) -> Preview:
    """What the person reviews before commit: accounts and targets, rows, checks, questions."""
    async with ws.tx(household_id) as tx:
        b = await _batch(tx, batch_id, lock=False)
        ext = await tx.documents.extraction(b.extraction_id) if b.extraction_id else None
    result = (ext.result if ext else None) or {}
    statement = statement_from_json(result["statement"]) if result.get("statement") else None
    return Preview(
        batch=b,
        statement=statement,
        needs=result.get("needs") or {},
        checks=ext.checks if ext else {},
        extractor=ext.extractor if ext else None,
        review_required=bool(ext and ext.status == "needs_review"),
    )


async def investments(
    ws: ImportWorkspace, household_id: UUID, batch_id: UUID
) -> investing.InvestmentsView:
    """What an investment statement adds to the preview: each row's activity, positions, GICs."""
    p = await preview(ws, household_id, batch_id)
    return investing.view(p.batch, p.statement, p.checks)


async def recent(ws: ImportWorkspace, household_id: UUID, limit: int = 50) -> list[BatchRow]:
    async with ws.tx(household_id) as tx:
        return await tx.imports.batches(limit)


# ================================================================== worker side


async def _as_uploader(
    ws: ImportJobWorkspace, household_id: UUID, batch_id: UUID
) -> ImportWorkspace:
    """What the job finds goes into the uploader's preview, so it looks with their eyes: no
    account, file or number they can't see is matched (M1.12 §3.3)."""
    async with ws.tx(household_id) as tx:
        b = await tx.imports.batch(batch_id)
    kind, _, user = b.created_by.partition(":") if b else ("", "", "")
    return ws.as_user(UUID(user)) if kind == "user" else ws


async def parse_batch(
    jobs: ImportJobWorkspace, tools: WorkerTools, household_id: UUID, batch_id: UUID
) -> str:
    """Store the upload as a document (first run) and parse it in the sandbox."""
    ws = await _as_uploader(jobs, household_id, batch_id)
    now = ws.clock.now()
    async with ws.tx(household_id) as tx:
        b = await tx.imports.batch(batch_id, lock=True)
        if b is None or b.status != "parsing":
            return "skipped"
        stored = await _store_upload(ws, tools, tx, b, household_id)
        if isinstance(stored, str):
            return stored
        b, data = stored
        saved = await tx.imports.saved_mappings()
    if b.intake_id is not None:
        ws.intake.delete(household_id, b.intake_id)
    parse_options = {
        k: b.options[k] for k in ("date_format", "mapping", "currency") if k in b.options
    }
    try:
        raw, pages = await tools.parser.parse(
            data, as_of=now.date(), options=parse_options, saved=saved
        )
        result = result_from_json(raw)
    except Exception as exc:  # the sandbox's codes, or a malformed answer
        code = str(getattr(exc, "code", "parse_crash"))
        await _fail(ws, household_id, batch_id, code)
        return code
    del pages
    async with ws.tx(household_id) as tx:
        b = await tx.imports.batch(batch_id, lock=True)
        if b is None or b.status != "parsing":  # discarded while parsing
            return "skipped"
        await _write_preview(ws, tx, b, result, extractor=None, review=False)
    return "parsed"


async def _store_upload(
    ws: ImportWorkspace, tools: WorkerTools, tx: ImportTx, b: BatchRow, household_id: UUID
) -> tuple[BatchRow, bytes] | str:
    if b.document_id is not None:  # a re-parse after an answer
        doc = await tx.documents.document(b.document_id)
        if doc is None or doc.blob_id is None:
            await _save_failed(ws, tx, b, "document_deleted")
            return "document_deleted"
        return b, await ws.blobs.get(household_id, tx.keys, doc.blob_id)
    sealed = ws.intake.get(household_id, b.intake_id) if b.intake_id else None
    if sealed is None or sealed[0] != tools.opener.version or b.intake_id is None:
        await _save_failed(ws, tx, b, "upload_missing")
        return "upload_missing"
    data = tools.opener.open(sealed[1:], intake_aad(household_id, b.intake_id))
    cipher = await tx.keys.cipher(KeyPurpose.PAYLOAD)
    content = _hex(cipher.hash(data))
    existing = await tx.documents.by_content(content, b.created_by)
    if existing is not None:
        earlier = await tx.imports.latest_batch_of(existing.document_id)
        await _save_failed(
            ws, tx, b, "duplicate_file", duplicate_of=earlier.batch_id if earlier else None
        )
        ws.intake.delete(household_id, b.intake_id)
        return "duplicate_file"
    ref = ws.blobs.put(household_id, cipher, data)
    document_id = ws.ids.new()
    await tx.documents.insert(
        NewDocument(
            document_id=document_id,
            person_id=b.person_id,
            format=b.format,
            blob_id=ref.blob_id,
            key_version=ref.key_version,
            content_hmac=content,
            bytes=len(data),
            pages=None,
            captured_via=b.captured_via,
            uploaded_by=b.created_by,
        )
    )
    b = replace(b, document_id=document_id, updated_at=ws.clock.now())
    await tx.imports.save_batch(b)
    return b, data


async def _save_failed(
    ws: ImportWorkspace, tx: ImportTx, b: BatchRow, code: str, *, duplicate_of: UUID | None = None
) -> None:
    await tx.imports.save_batch(
        replace(
            b,
            status="failed",
            needs=None,
            error_code=code,
            duplicate_of=duplicate_of,
            updated_at=ws.clock.now(),
        )
    )


async def _fail(ws: ImportWorkspace, household_id: UUID, batch_id: UUID, code: str) -> None:
    async with ws.tx(household_id) as tx:
        b = await tx.imports.batch(batch_id, lock=True)
        if b is not None and b.status in ("parsing", "extracting"):
            await _save_failed(ws, tx, b, code)


async def _write_preview(
    ws: ImportWorkspace,
    tx: ImportTx,
    b: BatchRow,
    result: ParseResult,
    *,
    extractor: str | None,
    review: bool,
    usage_id: UUID | None = None,
) -> None:
    """Store what was read (`extraction`) and turn the batch into a preview."""
    if b.document_id is None:  # pragma: no cover - parse_batch stores the document first
        raise ImportFlowError("internal")
    needs_doc = {
        "date_formats": list(result.needs.date_formats),
        "unknown_pdf": result.needs.unknown_pdf,
        "mapping": None
        if result.needs.mapping is None
        else {
            "header": None
            if result.needs.mapping.header is None
            else list(result.needs.mapping.header),
            "sample": [list(r) for r in result.needs.mapping.sample],
            "columns": result.needs.mapping.columns,
        },
    }
    statement = result.statement
    stored: dict[str, Any] = {"needs": needs_doc, "signature": result.signature}
    checks: dict[str, Any] = {}
    fields: dict[str, Any] = {}
    if statement is not None:
        cipher = await tx.keys.cipher(KeyPurpose.PAYLOAD)
        statement = redact(statement, lambda n: number_hash(cipher, n))
        require_redacted(statement)
        stored["statement"] = statement_to_json(statement)
        checks = _checks(statement, ws.clock.now().date())
        institution = (
            await tx.imports.institution_by_key(statement.institution)
            if statement.institution
            else None
        )
        targets = dict(b.options.get("targets") or {})
        targets.update(await _propose(tx, b, statement, institution, targets))
        options = dict(b.options)
        options["targets"] = targets
        options.pop("outside_rows", None)  # row numbers of an earlier reading
        debits = sum(1 for r in statement.rows if r.amount.is_negative())
        days = [r.posted_on for r in statement.rows]
        fields = {
            "parser": statement.parser,
            "institution_id": b.institution_id or (institution[0] if institution else None),
            "options": options,
            "counts": {
                "rows": len(statement.rows),
                "accounts": len(statement.accounts),
                "debits": debits,
                "credits": len(statement.rows) - debits,
                "warnings": len(statement.warnings),
                **(
                    {"positions": len(statement.positions), "gics": len(statement.gics)}
                    if statement.positions or statement.gics
                    else {}
                ),
            },
            "checks_ok": all(c["ok"] for c in checks.values()),
            "period_from": min(days) if days else None,
            "period_to": max(days) if days else None,
        }
    name = extractor or _extractor(result)
    status = "needs_review" if review else ("auto" if statement is not None else "failed")
    extraction_id = ws.ids.new()
    await tx.documents.add_extraction(
        NewExtraction(
            extraction_id=extraction_id,
            document_id=b.document_id,
            extractor=name,
            status=status,
            result=stored,
            checks=checks,
            error_code=None if statement is not None else _need(result) or "unreadable",
            llm_usage_id=usage_id,
        )
    )
    b = replace(
        b, extraction_id=extraction_id, updated_at=ws.clock.now(), error_code=None, **fields
    )
    if statement is None:
        b = replace(b, status="needs_input", needs=_need(result))
    else:
        b = replace(b, **_readiness(b, statement))
    await tx.imports.save_batch(b)


def _need(result: ParseResult) -> str | None:
    if result.needs.unknown_pdf:
        return "unknown_pdf"
    if result.needs.mapping is not None:
        return "mapping"
    if result.needs.date_formats:
        return "date_format"
    return None


def _extractor(result: ParseResult) -> str:
    if result.statement is not None:
        return result.statement.parser
    return {"pdf": "template", "csv": "csv", "ofx": "ofx", "qif": "qif"}[result.format]


def _checks(statement: ParsedStatement, as_of: date) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for a in statement.accounts:
        rows = [r for r in statement.rows if r.account_key == a.key]
        report = statement_checks.check(
            statement_checks.Statement(
                rows=[
                    statement_checks.Row(r.posted_on, r.amount, r.balance_after, r.in_text_layer)
                    for r in rows
                ],
                opening=a.opening,
                closing=a.closing,
                period_from=a.period_from,
                period_to=a.period_to,
                total_debits=a.total_debits,
                total_credits=a.total_credits,
                investments=investing.check_input(statement, a),
            ),
            as_of,
        ).value
        positions = [i for i, p in enumerate(statement.positions) if p.account_key == a.key]
        gics = [i for i, g in enumerate(statement.gics) if g.account_key == a.key]
        index = {id(r): i for i, r in enumerate(statement.rows)}
        out[a.key] = {
            "ok": report.ok,
            "results": {
                res.check.value: {
                    "verdict": res.verdict.value,
                    # File-wide row numbers, for highlighting in the preview.
                    "rows": [index[id(rows[i])] for i in res.failing_rows],
                    "difference": None if res.difference is None else res.difference.to_json(),
                    "positions": [positions[i] for i in res.failing_positions],
                    "gics": [gics[i] for i in res.failing_gics],
                }
                for res in report.results
            },
        }
    return out


async def _propose(
    tx: ImportTx,
    b: BatchRow,
    statement: ParsedStatement,
    institution: tuple[UUID, str] | None,
    answered: Mapping[str, str],
) -> dict[str, str]:
    """A target for each file account the person has not answered yet, when one is certain:
    a remembered account number, or M1.1's exact match. Otherwise it stays unanswered."""
    out: dict[str, str] = {}
    hint = b.options.get("account_hint")
    institution_id = b.institution_id or (institution[0] if institution else None)
    rows = await tx.ledger.accounts_for_matching(b.person_id)
    ledger = [
        account_match.LedgerAccount(
            account_id=a_id,
            institution_id=inst,
            currency=cur,
            kind=kind,
            masks=frozenset(),
            adapters=frozenset(),
            closed=closed,
        )
        for a_id, inst, cur, kind, closed in rows
    ]
    masks: dict[UUID, set[str]] = {}
    for account_id, mask, _adapter, _live in await tx.store.link_adapters():
        if mask:
            masks.setdefault(account_id, set()).add(mask)
    ledger = [replace(a, masks=frozenset(masks.get(a.account_id, set()))) for a in ledger]
    for a in statement.accounts:
        if a.key in answered:
            continue
        if a.number and a.number.startswith("hmac:"):
            known = await tx.imports.account_for_number(_hex(a.number))
            if known is not None:
                out[a.key] = str(known)
                continue
        if hint and len(statement.accounts) == 1 and any(str(r[0]) == hint for r in rows):
            out[a.key] = str(hint)
            continue
        kind, _ = ledger_kind(a.kind)
        found = account_match.match(
            account_match.SeenAccount(institution_id, a.currency, kind, a.mask), "file", ledger
        )
        if found.link_to is not None:
            out[a.key] = str(found.link_to)
    return out


# ------------------------------------------------------------------ Claude (worker)


async def extract_batch(  # noqa: PLR0911 - one return per outcome code
    jobs: ImportJobWorkspace, tools: WorkerTools, household_id: UUID, batch_id: UUID
) -> str:
    """Send the consented PDF to Claude, check its answer, and write a preview for review."""
    ws = await _as_uploader(jobs, household_id, batch_id)
    if tools.reader is None:
        await _back_to_unknown(ws, household_id, batch_id, "claude_unavailable")
        return "claude_unavailable"
    async with ws.tx(household_id) as tx:
        b = await tx.imports.batch(batch_id, lock=True)
        if b is None or b.status != "extracting" or b.document_id is None:
            return "skipped"
        doc = await tx.documents.document(b.document_id)
        if doc is None or doc.blob_id is None:
            await _save_failed(ws, tx, b, "document_deleted")
            return "document_deleted"
        try:
            await check_budget(tx.documents, tools.llm, ws.clock.now())
        except BudgetExhausted:
            await tx.imports.save_batch(
                replace(b, status="needs_input", needs="unknown_pdf", error_code="cap_reached")
            )
            return "cap_reached"
        data = await ws.blobs.get(household_id, tx.keys, doc.blob_id)
        document_id = b.document_id
    try:
        printed = await tools.parser.pdf_amounts(data)
        answer_ = await tools.reader.read(data)
    except Exception as exc:
        # Only the type: SDK errors can quote the request.
        code = "parse_crash" if hasattr(exc, "code") else "llm_unavailable"
        await _back_to_unknown(ws, household_id, batch_id, code)
        return code
    async with ws.tx(household_id) as tx:
        outcome = await record(tx.documents, ws.ids, tools.llm, document_id, answer_)
        b = await tx.imports.batch(batch_id, lock=True)
        if b is None or b.status != "extracting":
            return "skipped"
        if outcome.draft is None:
            await tx.imports.save_batch(
                replace(
                    b,
                    status="needs_input",
                    needs="unknown_pdf",
                    error_code=outcome.error_code,
                    updated_at=ws.clock.now(),
                )
            )
            return outcome.error_code or "unreadable"
        try:
            statement = draft_statement(outcome.draft, printed)
        except (StatementError, MoneyError) as exc:
            # An amount with too many decimals, or a currency we don't know.
            code = exc.code if isinstance(exc, StatementError) else "bad_amount"
            await tx.imports.save_batch(
                replace(b, status="needs_input", needs="unknown_pdf", error_code=f"llm_{code}")
            )
            return code
        await _write_preview(
            ws,
            tx,
            b,
            ParseResult(format="pdf", statement=statement),
            extractor=f"claude_vision:{_model_slug(outcome.model)}",
            review=True,
            usage_id=outcome.usage_id,
        )
    return "extracted"


def _model_slug(model: str) -> str:
    return re.sub(r"[^a-z0-9_.-]", "_", model.lower())


async def _back_to_unknown(
    ws: ImportWorkspace, household_id: UUID, batch_id: UUID, code: str
) -> None:
    async with ws.tx(household_id) as tx:
        b = await tx.imports.batch(batch_id, lock=True)
        if b is not None and b.status == "extracting":
            await tx.imports.save_batch(
                replace(
                    b,
                    status="needs_input",
                    needs="unknown_pdf",
                    error_code=code,
                    updated_at=ws.clock.now(),
                )
            )


def draft_statement(draft: StatementDraft, printed: Sequence[str]) -> ParsedStatement:
    """Claude's proposal as a statement. Amounts become Money only here, through `Money.of`;
    each row records whether its amount is printed in the PDF's text layer (None: no layer)."""
    printed_set = frozenset(Decimal(p) for p in printed)
    accounts: list[ParsedAccount] = []
    for a in draft.accounts:
        cur = currency(a.currency)
        parsed = ParsedAccount(
            key=a.key,
            currency=cur.code,
            name=a.name,
            kind=investing.file_kind(a.kind),
            last4=a.last4,
            opening=None if a.opening is None else Money.of(a.opening, cur),
            closing=None if a.closing is None else Money.of(a.closing, cur),
            closing_on=a.period_to,
            period_from=a.period_from,
            period_to=a.period_to,
        )
        accounts.append(investing.account_facts(draft, a, parsed, printed_set))
    by_key = {a.key: a for a in accounts}
    rows = [_draft_row(r, by_key[r.account], printed_set) for r in draft.rows]
    positions, gics = investing.positions_of(draft, by_key, printed_set)
    return ParsedStatement(
        format="pdf",
        parser="claude_vision",
        institution=None,
        accounts=tuple(accounts),
        rows=tuple(rows[:MAX_PREVIEW_ROWS]),
        warnings=("claude_extraction",),
        positions=positions,
        gics=gics,
    )


def _draft_row(r: DraftRow, account: ParsedAccount, printed: Set[Decimal]) -> ParsedRow:
    cur = currency(account.currency)
    amount = Money.of(r.amount, cur)
    activity = investing.activity_of(r, account)
    if activity is not None:
        # The direction of money in or out comes from what the row is, not from a sign Claude
        # chose: investment statements rarely print one (M1.4 §3.2).
        booked = investment_flows.book(activity, amount, r.description).value
        amount = booked.amount if booked is not None else amount
    return ParsedRow(
        account_key=r.account,
        posted_on=r.posted_on,
        amount=amount,
        description=r.description,
        balance_after=None if r.balance_after is None else Money.of(r.balance_after, cur),
        confidence=r.confidence,
        in_text_layer=(abs(r.amount) in printed) if printed else None,
        activity=None if activity is None else activity.value,
    )


# ------------------------------------------------------------------ file adapter source


def _external_ids(
    cipher: HouseholdCipher, statement: ParsedStatement, accounts: Mapping[str, Any]
) -> list[str]:
    external = {k: str(v["external_account_id"]) for k, v in accounts.items()}
    return [
        "file:" + _hex(cipher.hash(basis.encode()))
        for basis in identity_basis(statement.rows, external)
    ]


def balance_as_of(day: date) -> datetime:
    """A statement balance is as of the end of its closing day (UTC; one statement a month
    makes the time zone immaterial to the 35-day freshness window)."""
    return datetime.combine(day, time(23, 59, 59), tzinfo=UTC)


async def read_batches(
    ws: ImportWorkspace, household_id: UUID, connection_id: UUID, after_seq: int
) -> list[FetchPage]:
    """Committed batches of a file connection after `after_seq`, one page each (§3.7)."""
    pages: list[FetchPage] = []
    async with ws.tx(household_id) as tx:
        cipher = await tx.keys.cipher(KeyPurpose.PAYLOAD)
        for b in await tx.imports.committed_after(connection_id, after_seq):
            statement = await _statement(tx, b)
            mapped = b.options.get("accounts") or {}
            if statement is None or b.seq is None or b.committed_at is None:
                continue  # pragma: no cover - commit always records both
            pages.append(_page(b, statement, mapped, cipher))
    return pages


def _page(
    b: BatchRow, statement: ParsedStatement, mapped: Mapping[str, Any], cipher: HouseholdCipher
) -> FetchPage:
    if b.committed_at is None:
        raise ValueError("batch is not committed")  # the caller checks; never reached
    estimated = statement.parser.startswith("claude_vision")
    ids = _external_ids(cipher, statement, mapped)
    items: list[RawItem] = []
    external = {k: str(v["external_account_id"]) for k, v in mapped.items()}
    outside = investing.outside_rows(b.options)
    for n, (row, ext) in enumerate(zip(statement.rows, ids, strict=True)):
        account = external[row.account_key]
        typed: dict[str, object] = {}
        if row.activity is not None:
            typed = {"activity": row.activity, "from_outside": n in outside}
        items.append(
            RawItem(
                kind="statement_line",
                # Unique per batch (so each file's rows are kept as its own raw records);
                # the transaction id comes from `id`, the same in every file (§3.5).
                external_id=f"{b.batch_id}:{ext.removeprefix('file:')}",
                payload={
                    "batch": str(b.batch_id),
                    "account": account,
                    "id": ext,
                    "posted_on": row.posted_on.isoformat(),
                    "amount": row.amount.to_json(),
                    "description": row.description,
                    "estimated": estimated,
                    **typed,
                },
                observed_at=b.committed_at,
                batch_id=b.batch_id,
            )
        )
    seen: list[AccountSeen] = []
    checks_ok = b.checks_ok is not False
    for a in statement.accounts:
        account = str(mapped[a.key]["external_account_id"])
        kind, subtype = ledger_kind(a.kind)
        seen.append(
            AccountSeen(
                external_account_id=account,
                name=a.name or _default_name(a, kind),
                kind=kind,
                currency=a.currency,
                mask=a.mask,
                subtype=subtype,
            )
        )
        day = a.closing_on or a.period_to
        if a.closing is None or day is None:
            continue
        items.append(
            RawItem(
                kind="balance",
                external_id=f"{b.batch_id}:balance:{account}",
                payload={
                    "batch": str(b.batch_id),
                    "account": account,
                    "as_of": balance_as_of(day).isoformat(),
                    "current": a.closing.to_json(),
                    "available": None if a.available is None else a.available.to_json(),
                    # A balance the rows reconcile to is the institution's own figure.
                    "verified": checks_ok and a.opening is not None and not estimated,
                },
                observed_at=b.committed_at,
                batch_id=b.batch_id,
            )
        )
    items.extend(investing.holding_items(b, statement, external, b.committed_at))
    return FetchPage(items=items, accounts=seen, cursor=str(b.seq))


# ================================================================== purge (M1.3 §3.10)

PURGE_GRACE = timedelta(days=1)  # files younger than this may belong to a write in flight


@dataclass(frozen=True, slots=True)
class PurgeCounts:
    blobs: int = 0
    intakes: int = 0


async def purge_orphans(ws: ImportWorkspace, household_id: UUID) -> PurgeCounts:
    """Delete files no row points at any more: sealed blobs of deleted documents (a crash
    between the row update and the unlink leaves them) and uploads that will never be parsed
    (discarded, failed, or whose batch was never written). Only files older than a day."""
    before = ws.clock.now() - PURGE_GRACE
    blobs = ws.blobs.stale(household_id, before)
    intakes = ws.intake.stale(household_id, before)
    if not blobs and not intakes:
        return PurgeCounts()
    async with ws.tx(household_id) as tx:
        live_blobs = await tx.documents.referenced_blobs(blobs)
        waiting = await tx.imports.awaiting_intakes(intakes)
    gone_blobs = sum(ws.blobs.delete(household_id, b) for b in blobs if b not in live_blobs)
    gone_intakes = 0
    for intake in intakes:
        if intake not in waiting:
            ws.intake.delete(household_id, intake)
            gone_intakes += 1
    return PurgeCounts(gone_blobs, gone_intakes)


def purge_households(ws: ImportWorkspace) -> list[UUID]:
    """Households with files on disk (directory names: no cross-household database read)."""
    return sorted({*ws.blobs.households(), *ws.intake.households()})
