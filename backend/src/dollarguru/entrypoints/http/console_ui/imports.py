"""Console pages for M1.2 (docs/specs/M1.2.md §8).

- Household > Imports: upload a statement, the full preview (including the generic column
  mapper the phone leaves to the console), commit, undo, discard, the per-file Claude consent
  and deleting the stored file.
- Household > Accounts: manual accounts, dated balances and manual transactions (FR-005), on
  the M0.8 form layer.

Every page runs as dg_app in the signed-in person's household and calls the same application
services as the `/v1` routes, with the same role rule (accounts.manage to change anything).
Errors come back to the page as a short code, never as file contents.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from datetime import date
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict
from pydantic import Field as PydanticField
from starlette.datastructures import FormData, UploadFile

from dollarguru.contexts.connectivity.application import entries, health, imports
from dollarguru.contexts.connectivity.application.import_ports import BatchRow
from dollarguru.contexts.connectivity.domain.importers.model import MAX_BYTES, StatementError
from dollarguru.contexts.identity.application import households as svc
from dollarguru.contexts.ledger.application.accounts import (
    ACCOUNT_KINDS,
    REGISTERED_PLANS,
    AccountPatch,
    LedgerError,
)
from dollarguru.contexts.ledger.application.projection import TXN_KINDS
from dollarguru.core.currency import DEFAULT_CURRENCIES
from dollarguru.core.errors import MoneyError
from dollarguru.core.ids import HouseholdId, UserId
from dollarguru.core.money import Money
from dollarguru.db.idempotency import (
    IdempotencyKeyInvalidError,
    IdempotencyKeyMismatchError,
    request_hash,
    run_once,
)
from dollarguru.db.session import household_scope
from dollarguru.entrypoints.connectivity import BoundWorkspace
from dollarguru.entrypoints.http.console_ui.connectivity import _base, _can_manage, _workspace
from dollarguru.entrypoints.http.console_ui.forms import Field, FormSpec, FormState, parse
from dollarguru.entrypoints.http.console_ui.pages import _actor as identity_actor
from dollarguru.entrypoints.http.console_ui.security import ConsoleUser, User, render
from dollarguru.entrypoints.http.imports import claude_limits, detail_out, investments_out
from dollarguru.entrypoints.http.wiring import make_tx

router = APIRouter(prefix="/console", include_in_schema=False)

ROWS_PER_PAGE = 100
_CODE = re.compile(r"^[a-z_]{1,40}$")
# What the page says for each error code; anything else shows the bare code.
MESSAGES = {
    "unsupported_format": "This file is not a CSV, OFX, QFX, QIF or PDF statement.",
    "too_large": "Statements are at most 20 MB.",
    "empty_file": "The file is empty.",
    "unsafe_file": "The file was refused: it contains a declaration statements never need.",
    "duplicate_file": "You already imported this exact file.",
    "bad_mapping": "That column mapping does not read the file. Check the columns.",
    "bad_date_format": "That date format does not fit every row.",
    "worker_unavailable": "The import worker is not running. Try again shortly.",
    "cap_reached": "This month's Claude reading budget is used up.",
    "claude_disabled": "Reading statements with Claude is turned off on this server.",
    "checks_failed": "A statement check failed. Review the flagged rows, then commit anyway.",
    "out_of_sight": "Some of these transactions are in an account you can't see.",
    "not_your_login": "Only they can add accounts of their own.",
    "unknown_target_account": "That account is gone. Choose another one.",
    "annotated": "Some rows have a note, split or transfer link. Remove those first.",
    "syncing": "This connection is syncing right now. Try again in a moment.",
    "not_found": "Not found.",
    "conflict": "That is not possible in this import's current state.",
    "invalid_input": "Check the values and try again.",
    "bad_type": "Only an investment or GIC account can be a registered plan.",
    "invalid_money": "Amounts are plain numbers like -12.50.",
    "permission_denied": "Your role may not change accounts.",
}


# What a statement check is called when it fails.
CHECK_WORDS = {
    "reconciliation": "opening balance and rows don't add up to the closing balance",
    "positions_total": "holdings and cash don't add up to the closing value",
    "unit_price": "units times price isn't the printed value",
    "gic_dates": "a GIC matures before it is issued",
    "text_layer": "a number isn't printed in the PDF",
}


def _message(code: str | None) -> str | None:
    if code is None or not _CODE.match(code):
        return None
    return MESSAGES.get(code, code.replace("_", " ").capitalize() + ".")


def _actor(user: ConsoleUser) -> str:
    return f"user:{user.principal.user_id}"


def _household(user: ConsoleUser) -> HouseholdId | None:
    return user.principal.household_id


def _require_manage(user: ConsoleUser) -> None:
    if not _can_manage(user):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "permission_denied", "message": "your role may not manage accounts"},
        )


def _see(path: str, error: str | None = None) -> RedirectResponse:
    target = f"{path}?error={error}" if error else path
    return RedirectResponse(target, status_code=status.HTTP_303_SEE_OTHER)


def _code(exc: Exception) -> str:
    if isinstance(exc, imports.ImportFlowError | LedgerError | StatementError):
        return exc.code
    if isinstance(exc, health.NotFoundError):
        return "not_found"
    if isinstance(exc, health.InvalidInputError):  # here only the type form raises it
        return "bad_type"
    if isinstance(exc, MoneyError | ValueError):
        return "invalid_money"
    return "conflict"


_HANDLED = (imports.ImportFlowError, LedgerError, StatementError, health.ConnectivityError)


async def _act(
    request: Request,
    user: ConsoleUser,
    action: Callable[[BoundWorkspace, UUID], Awaitable[Any]],
    *,
    back: str,
    done: Callable[[Any], str] | None = None,
) -> Response:
    """Run one change in the household and go back to `back` (or `done(result)`)."""
    hh = _household(user)
    if hh is None:
        return _see("/console/imports")
    _require_manage(user)
    p = user.principal
    try:
        async with household_scope(
            request.app.state.session_factory, hh, user_id=p.user_id
        ) as session:
            result = await action(_workspace(request).on(session, hh), hh)
    except _HANDLED as exc:
        return _see(back, _code(exc))
    return _see(done(result) if done else back)


# ───────────── household > imports


@router.get("/imports")
async def imports_page(
    request: Request, user: User, error: str | None = Query(default=None, max_length=40)
) -> HTMLResponse:
    hh = _household(user)
    if hh is None:
        return render("no_household.html", **_base(user, "imports"))
    async with household_scope(
        request.app.state.session_factory, hh, user_id=user.principal.user_id
    ) as session:
        recent = await imports.recent(_workspace(request).on(session, hh), hh)
    return render(
        "imports.html",
        imports=recent,
        error=_message(error),
        can_manage=_can_manage(user),
        max_mb=MAX_BYTES // (1024 * 1024),
        **_base(user, "imports"),
    )


@router.post("/imports")
async def upload(request: Request, user: User) -> Response:
    form = await request.form()
    file = form.get("file")
    if not isinstance(file, UploadFile):
        return _see("/console/imports", "empty_file")
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        return _see("/console/imports", "too_large")

    async def go(ws: BoundWorkspace, hh: UUID) -> BatchRow:
        return await imports.upload(ws, hh, data, actor=_actor(user), captured_via="console")

    return await _act(
        request, user, go, back="/console/imports", done=lambda b: f"/console/imports/{b.batch_id}"
    )


def _accounts_for(
    views: list[health.AccountView], currency: str | None = None
) -> list[tuple[str, str]]:
    return [
        (str(v.account.account_id), v.account.nickname or v.account.name)
        for v in views
        if v.account.status != "closed" and (currency is None or v.account.currency == currency)
    ]


@router.get("/imports/{batch_id}")
async def import_page(
    request: Request,
    user: User,
    batch_id: UUID,
    page: int = Query(default=0, ge=0, le=10_000),
    error: str | None = Query(default=None, max_length=40),
) -> HTMLResponse:
    hh = _household(user)
    if hh is None:
        return render("no_household.html", **_base(user, "imports"))
    async with household_scope(
        request.app.state.session_factory, hh, user_id=user.principal.user_id
    ) as session:
        ws = _workspace(request).on(session, hh)
        try:
            preview = await imports.preview(ws, hh, batch_id)
            found = investments_out(batch_id, await imports.investments(ws, hh, batch_id))
        except imports.ImportFlowError as exc:
            raise HTTPException(exc.status, {"code": exc.code, "message": str(exc)}) from None
        accounts = await health.accounts_overview(ws, hh)
    detail = detail_out(preview, page * ROWS_PER_PAGE, ROWS_PER_PAGE)
    working = detail.batch.status in ("parsing", "extracting")
    limits = claude_limits()
    return render(
        "import_detail.html",
        d=detail,
        inv=found,
        activity={r.index: r for r in found.rows},
        has_buys=any(
            r.activity == "buy" and page * ROWS_PER_PAGE <= r.index < (page + 1) * ROWS_PER_PAGE
            for r in found.rows
        ),
        plans={a.key: a.registered_plan for a in found.accounts},
        check_words=CHECK_WORDS,
        page=page,
        pages=max(1, -(-detail.rows_total // ROWS_PER_PAGE)),
        targets={
            a.key: [("new", "A new account"), *_accounts_for(accounts, a.currency)]
            for a in detail.accounts
        },
        working=working,
        claude_enabled=limits.enabled,
        claude_cap=f"{limits.settings.monthly_cap_micros / 1_000_000:.2f}",
        claude_model=limits.settings.model,
        error=_message(error),
        can_manage=_can_manage(user),
        **_base(user, "imports"),
    )


def _int(form: Mapping[str, Any], name: str) -> int | None:
    raw = str(form.get(name) or "").strip()
    if not raw:
        return None
    if not raw.isdigit() or len(raw) > 3:  # noqa: PLR2004 - a column index
        raise StatementError("bad_mapping")
    return int(raw)


def _mapping(form: Mapping[str, Any]) -> dict[str, Any] | None:
    """The column mapper's fields as the JSON `ColumnMapping.from_json` reads."""
    if not str(form.get("map_date") or "").strip():
        return None
    description = [
        c for c in (_int(form, "map_description"), _int(form, "map_description2")) if c is not None
    ]
    currency = str(form.get("map_currency") or "CAD").strip().upper()
    if currency not in DEFAULT_CURRENCIES:
        raise StatementError("bad_currency")
    amount = _int(form, "map_amount")
    return {
        "date": _int(form, "map_date"),
        "description": description,
        "amounts": [[amount, currency]] if amount is not None else [],
        "debit": _int(form, "map_debit"),
        "credit": _int(form, "map_credit"),
        "balance": _int(form, "map_balance"),
        "negate": form.get("map_negate") in ("on", "true", "1"),
        "currency": currency,
    }


async def _outside(
    request: Request, user: ConsoleUser, batch_id: UUID, form: FormData
) -> list[int] | None:
    """The purchases ticked on this page of rows, plus the earlier choice on the other pages."""
    hh = _household(user)
    page = str(form["outside_page"])
    if hh is None or not page.isdigit():
        return None
    ticked = {int(v) for v in form.getlist("outside") if isinstance(v, str) and v.isdigit()}
    async with household_scope(
        request.app.state.session_factory, hh, user_id=user.principal.user_id
    ) as session:
        try:
            view = await imports.investments(_workspace(request).on(session, hh), hh, batch_id)
        except imports.ImportFlowError:
            return None  # the answer itself reports it
    elsewhere = {r.index for r in view.rows if r.outside and r.index // ROWS_PER_PAGE != int(page)}
    return sorted(ticked | elsewhere)


@router.post("/imports/{batch_id}/answer")
async def answer(request: Request, user: User, batch_id: UUID) -> Response:
    form = await request.form()
    back = f"/console/imports/{batch_id}"
    try:
        mapping = _mapping(form)
    except StatementError as exc:
        return _see(back, exc.code)
    targets = {
        str(k).removeprefix("target:"): str(v)
        for k, v in form.items()
        if str(k).startswith("target:") and str(v)
    }
    date_format = str(form.get("date_format") or "").strip() or None
    outside = await _outside(request, user, batch_id, form) if "outside_page" in form else None
    answers = imports.Answers(
        outside_rows=outside,
        date_format=date_format,
        mapping=mapping,
        save_mapping=form.get("save_mapping") in ("on", "true", "1"),
        targets=targets or None,
    )

    async def go(ws: BoundWorkspace, hh: UUID) -> object:
        return await imports.answer(ws, hh, batch_id, answers, actor=_actor(user))

    return await _act(request, user, go, back=back)


@router.post("/imports/{batch_id}/{action}")
async def import_action(
    request: Request,
    user: User,
    batch_id: UUID,
    action: Literal["commit", "undo", "discard", "claude"],
) -> Response:
    form = await request.form()
    force = form.get("force") in ("on", "true", "1")
    keep = form.get("include_positions") in ("on", "true", "1")
    actor = _actor(user)

    async def go(ws: BoundWorkspace, hh: UUID) -> object:
        if action == "commit":
            return await imports.commit(
                ws, hh, batch_id, actor=actor, force=force, include_positions=keep
            )
        if action == "undo":
            return await imports.undo(ws, hh, batch_id, actor=actor)
        if action == "discard":
            return await imports.discard(ws, hh, batch_id, actor=actor)
        return await imports.request_claude(ws, hh, batch_id, actor=actor, tools=claude_limits())

    return await _act(request, user, go, back=f"/console/imports/{batch_id}")


@router.post("/documents/{document_id}/delete")
async def delete_document(request: Request, user: User, document_id: UUID) -> Response:
    async def go(ws: BoundWorkspace, hh: UUID) -> object:
        return await imports.delete_document(ws, hh, document_id, actor=_actor(user))

    return await _act(request, user, go, back="/console/imports")


# ───────────── household > accounts (manual entry)


class _In(BaseModel):
    model_config = ConfigDict(extra="ignore")


_AMOUNT = r"^-?\d{1,13}(\.\d{1,4})?$"


class ManualAccountForm(_In):
    name: str = PydanticField(min_length=1, max_length=120)
    kind: str
    currency: str = PydanticField(pattern=r"^[A-Z]{3}$")
    owner: UUID | None = None
    visibility: Literal["shared", "balance_only", "private"] | None = None
    opening_balance: str | None = PydanticField(default=None, pattern=_AMOUNT)
    opening_on: date | None = None


class BalanceForm(_In):
    amount: str = PydanticField(pattern=_AMOUNT)
    on: date


class TxnForm(_In):
    posted_on: date
    amount: str = PydanticField(pattern=_AMOUNT)
    description: str = PydanticField(min_length=1, max_length=200)
    kind: str | None = None


LEVEL_CHOICES = [
    ("shared", "Shared: everyone sees the account and its transactions"),
    ("balance_only", "Balance only: others see the balance, not the transactions"),
    ("private", "Private: others don't see that it exists"),
]


def account_spec(people: list[tuple[str, str]]) -> FormSpec:
    kinds = [(k, k.replace("_", " ").capitalize()) for k in sorted(ACCOUNT_KINDS)]
    return FormSpec(
        "account", "Add a manual account", "/console/accounts", "Add account", ManualAccountForm,
        [
            Field("name", "Name", required=True, max_length=120,
                  help="A GIC, pension, private loan, cash: anything no bank feed covers."),
            Field("kind", "Kind", kind="select", required=True, choices=kinds),
            Field("currency", "Currency", kind="select", required=True,
                  choices=[(c, c) for c in sorted(DEFAULT_CURRENCIES)]),
            Field("owner", "Owner", kind="select", choices=[("", "You"), *people],
                  help="Joint? Add the other owner on the account's page."),
            Field("visibility", "Who sees it", kind="select",
                  choices=[("", "As your new accounts start"), *LEVEL_CHOICES]),
            Field("opening_balance", "Opening balance", help="Optional, e.g. 2500.00"),
            Field("opening_on", "Balance date", kind="date"),
        ],
    )  # fmt: skip


class TypeForm(_In):
    kind: str
    registered_plan: str | None = None


def type_spec(account_id: UUID) -> FormSpec:
    label = {"fixed_income_holder": "GICs and bonds", "investment": "Investments"}
    kinds = [(k, label.get(k, k.replace("_", " ").capitalize())) for k in sorted(ACCOUNT_KINDS)]
    plans = [("", "None"), *((p, p.replace("_", " ")) for p in sorted(REGISTERED_PLANS))]
    return FormSpec(
        "type", "Type and plan", f"/console/accounts/{account_id}/type", "Save type", TypeForm,
        [
            Field("kind", "Type", kind="select", required=True, choices=kinds),
            Field("registered_plan", "Registered plan", kind="select", choices=plans,
                  help="Only for investments and GICs. Contributions to it are filed again."),
        ],
    )  # fmt: skip


def balance_spec(account_id: UUID) -> FormSpec:
    return FormSpec(
        "balance", "Record a balance", f"/console/accounts/{account_id}/balances", "Save balance",
        BalanceForm,
        [
            Field("amount", "Balance", required=True,
                  help="What you own as a positive number; what you owe as negative."),
            Field("on", "On", kind="date", required=True),
        ],
    )  # fmt: skip


def txn_spec(account_id: UUID) -> FormSpec:
    kinds = [("", "Work it out"), *((k, k.replace("_", " ")) for k in sorted(TXN_KINDS))]
    return FormSpec(
        "txn", "Add a transaction", f"/console/accounts/{account_id}/transactions",
        "Add transaction", TxnForm,
        [
            Field("posted_on", "Date", kind="date", required=True),
            Field("amount", "Amount", required=True, help="Money out is negative, e.g. -24.50"),
            Field("description", "Description", required=True, max_length=200),
            Field("kind", "Kind", kind="select", choices=kinds),
        ],
    )  # fmt: skip


async def _people(request: Request, user: ConsoleUser, hh: HouseholdId) -> list[tuple[str, str]]:
    actor = identity_actor(user)
    if actor is None:  # the caller checked the household; never reached
        raise ValueError("console user has no household")
    async with household_scope(
        request.app.state.session_factory, hh, user_id=user.principal.user_id
    ) as session:
        people = await svc.persons(make_tx(session), actor)
    return [(str(p.id), p.display_name) for p in people]


async def _accounts_page(
    request: Request,
    user: ConsoleUser,
    state: FormState | None = None,
    status_code: int = 200,
    error: str | None = None,
) -> HTMLResponse:
    hh = _household(user)
    if hh is None:
        return render("no_household.html", **_base(user, "accounts"))
    async with household_scope(
        request.app.state.session_factory, hh, user_id=user.principal.user_id
    ) as session:
        views = await health.accounts_overview(_workspace(request).on(session, hh), hh)
    people = await _people(request, user, hh)
    return render(
        "accounts.html",
        status_code=status_code,
        accounts=views,
        form_state=state or FormState(account_spec(people)),
        error=error,
        can_manage=_can_manage(user),
        **_base(user, "accounts"),
    )


@router.get("/accounts")
async def accounts_page(request: Request, user: User) -> HTMLResponse:
    return await _accounts_page(request, user)


async def _once(
    request: Request,
    user: ConsoleUser,
    spec: FormSpec,
    model: BaseModel,
    state: FormState,
    action: Callable[[BoundWorkspace, UUID], Awaitable[Any]],
) -> Any:
    """Run `action` once per form idempotency key, in one household transaction."""
    hh = _household(user)
    if hh is None:  # checked by the caller; never reached
        raise ValueError("console user has no household")
    async with household_scope(
        request.app.state.session_factory, hh, user_id=user.principal.user_id
    ) as session:
        ws = _workspace(request).on(session, hh)
        result: dict[str, Any] = {}

        async def handler() -> object:
            out = await action(ws, hh)
            result["out"] = out
            return {"id": str(out) if out is not None else None}

        stored = await run_once(
            session,
            user_id=UserId(user.principal.user_id),
            key=state.idempotency_key,
            fingerprint=request_hash("POST", spec.action, model.model_dump(mode="json")),
            now=user.deps.clock.now(),
            status_code=200,
            handler=handler,
        )
    return result.get("out", stored)


def _money(amount: str, currency: str) -> Money:
    return Money.from_json({"amount": amount, "currency": currency})


@router.post("/accounts")
async def create_account(request: Request, user: User) -> Response:
    hh = _household(user)
    if hh is None:
        return _see("/console/accounts")
    _require_manage(user)
    spec = account_spec(await _people(request, user, hh))
    model, state = parse(spec, dict(await request.form()))
    if not isinstance(model, ManualAccountForm):
        return await _accounts_page(request, user, state, status.HTTP_422_UNPROCESSABLE_CONTENT)

    async def go(ws: BoundWorkspace, hh: UUID) -> UUID:
        return await entries.create_account(
            ws,
            hh,
            entries.ManualAccount(
                name=model.name,
                kind=model.kind,
                currency=model.currency,
                owners=[(model.owner, 10_000)] if model.owner else [],
                visibility=model.visibility,
                opening_balance=_money(model.opening_balance, model.currency)
                if model.opening_balance
                else None,
                opening_on=model.opening_on,
            ),
            actor=_actor(user),
        )

    try:
        await _once(request, user, spec, model, state, go)
    except (*_HANDLED, MoneyError, IdempotencyKeyInvalidError, IdempotencyKeyMismatchError) as exc:
        failed = FormState(spec, state.values, message=_message(_code(exc)))
        return await _accounts_page(request, user, failed, status.HTTP_409_CONFLICT)
    return _see("/console/accounts")


async def _account_page(
    request: Request,
    user: ConsoleUser,
    account_id: UUID,
    forms: dict[str, FormState] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    hh = _household(user)
    if hh is None:
        return render("no_household.html", **_base(user, "accounts"))
    async with household_scope(
        request.app.state.session_factory, hh, user_id=user.principal.user_id
    ) as session:
        ws = _workspace(request).on(session, hh)
        try:
            view, findings, routes = await health.account_detail(ws, hh, account_id)
            txns = await health.transactions(
                ws, hh, account_id, before=None, limit=50, include_superseded=False
            )
        except health.NotFoundError:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, {"code": "not_found", "message": "no such account"}
            ) from None
    forms = forms or {}
    a = view.account
    current = {"kind": a.kind, "registered_plan": a.registered_plan or ""}
    return render(
        "account_detail.html",
        status_code=status_code,
        view=view,
        routes=routes,
        txns=txns,
        guessed=any(f.check == "unmapped_subtype" for f in findings),
        type=forms.get("type") or FormState(type_spec(account_id), current),
        balance=forms.get("balance") or FormState(balance_spec(account_id)),
        txn=forms.get("txn") or FormState(txn_spec(account_id)),
        can_manage=_can_manage(user),
        **_base(user, "accounts"),
    )


@router.get("/accounts/{account_id}")
async def account_page(request: Request, user: User, account_id: UUID) -> HTMLResponse:
    return await _account_page(request, user, account_id)


async def _currency(request: Request, user: ConsoleUser, account_id: UUID) -> str:
    hh = _household(user)
    if hh is None:  # checked by the caller; never reached
        raise ValueError("console user has no household")
    async with household_scope(
        request.app.state.session_factory, hh, user_id=user.principal.user_id
    ) as session:
        view, _, _ = await health.account_detail(
            _workspace(request).on(session, hh), hh, account_id
        )
    return view.account.currency


async def _account_form(
    request: Request,
    user: ConsoleUser,
    account_id: UUID,
    spec: FormSpec,
    action: Callable[[BaseModel, str], Callable[[BoundWorkspace, UUID], Awaitable[Any]]],
) -> Response:
    if _household(user) is None:
        return _see("/console/accounts")
    _require_manage(user)
    model, state = parse(spec, dict(await request.form()))
    if model is None:
        return await _account_page(
            request, user, account_id, {spec.id: state}, status.HTTP_422_UNPROCESSABLE_CONTENT
        )
    try:
        currency = await _currency(request, user, account_id)
        await _once(request, user, spec, model, state, action(model, currency))
    except (*_HANDLED, MoneyError, IdempotencyKeyInvalidError, IdempotencyKeyMismatchError) as exc:
        failed = FormState(spec, state.values, message=_message(_code(exc)))
        return await _account_page(
            request, user, account_id, {spec.id: failed}, status.HTTP_409_CONFLICT
        )
    return _see(f"/console/accounts/{account_id}")


@router.post("/accounts/{account_id}/type")
async def set_type(request: Request, user: User, account_id: UUID) -> Response:
    def action(
        model: BaseModel, _currency: str
    ) -> Callable[[BoundWorkspace, UUID], Awaitable[Any]]:
        if not isinstance(model, TypeForm):  # parse used this form's model; never reached
            raise TypeError(type(model).__name__)
        patch = AccountPatch(
            kind=model.kind,
            registered_plan=model.registered_plan,
            clear_registered_plan=model.registered_plan is None,
        )

        async def go(ws: BoundWorkspace, hh: UUID) -> None:
            await health.patch_account(ws, hh, account_id, patch, actor=_actor(user))

        return go

    return await _account_form(request, user, account_id, type_spec(account_id), action)


@router.post("/accounts/{account_id}/balances")
async def add_balance(request: Request, user: User, account_id: UUID) -> Response:
    def action(model: BaseModel, currency: str) -> Callable[[BoundWorkspace, UUID], Awaitable[Any]]:
        if not isinstance(model, BalanceForm):  # parse used this form's model; never reached
            raise TypeError(type(model).__name__)

        async def go(ws: BoundWorkspace, hh: UUID) -> None:
            await entries.add_balance(
                ws, hh, account_id, _money(model.amount, currency), model.on, actor=_actor(user)
            )

        return go

    return await _account_form(request, user, account_id, balance_spec(account_id), action)


@router.post("/accounts/{account_id}/transactions")
async def add_transaction(request: Request, user: User, account_id: UUID) -> Response:
    def action(model: BaseModel, currency: str) -> Callable[[BoundWorkspace, UUID], Awaitable[Any]]:
        if not isinstance(model, TxnForm):  # parse used this form's model; never reached
            raise TypeError(type(model).__name__)

        async def go(ws: BoundWorkspace, hh: UUID) -> UUID:
            txn_id, _ = await entries.add_transaction(
                ws,
                hh,
                entries.ManualTxn(
                    account_id,
                    model.posted_on,
                    _money(model.amount, currency),
                    model.description,
                    model.kind or None,
                ),
                actor=_actor(user),
            )
            return txn_id

        return go

    return await _account_form(request, user, account_id, txn_spec(account_id), action)


@router.post("/transactions/{txn_id}/void")
async def void_transaction(request: Request, user: User, txn_id: UUID) -> Response:
    form = await request.form()
    account = str(form.get("account_id") or "")
    back = (
        f"/console/accounts/{account}"
        if re.fullmatch(r"[0-9a-f-]{36}", account)
        else "/console/accounts"
    )

    async def go(ws: BoundWorkspace, hh: UUID) -> object:
        return await entries.void_transaction(ws, hh, txn_id, actor=_actor(user))

    return await _act(request, user, go, back=back)
