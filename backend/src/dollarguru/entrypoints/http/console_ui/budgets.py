"""Console pages for budgets (docs/specs/M1.9.md §7), in the session's household as dg_app.

They call the same services as /v1. Reading needs `household.read`; the forms show, and their
handlers work, only for members with `budgets.edit`.
"""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator, Awaitable, Callable, Collection
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import FormData

from dollarguru.contexts.identity.domain.roles import Permission, Role, allows
from dollarguru.contexts.ledger.application.classification import CategoryRow
from dollarguru.contexts.ledger.infrastructure.search_store import SqlSearchStore
from dollarguru.contexts.planning.application import budgets
from dollarguru.core.errors import MoneyError
from dollarguru.core.money import Money
from dollarguru.db.idempotency import (
    IdempotencyKeyInvalidError,
    IdempotencyKeyMismatchError,
    request_hash,
    run_once,
)
from dollarguru.db.session import household_scope
from dollarguru.engines import budgets as engine
from dollarguru.entrypoints.http.budgets import schedule_of
from dollarguru.entrypoints.http.console_ui.security import ConsoleUser, User, render
from dollarguru.entrypoints.planning import desk, reader

router = APIRouter(prefix="/console", include_in_schema=False)

BLANK_LINES = 4
SHOWN = 100
PERIODS = {
    "monthly": "Every month",
    "quarterly": "Every three months",
    "annual": "Every year",
    "biweekly": "Every two weeks",
    "semimonthly": "Twice a month",
    "event": "Once, from start to end",
}
STATUS = {
    "on_track": ("On track", "ok"),
    "near": ("Near the limit", "warn"),
    "heading_over": ("Heading over", "warn"),
    "over": ("Over", "fail"),
}


def _can_edit(user: ConsoleUser) -> bool:
    role = user.principal.role
    return role is not None and allows(Role(role), Permission.BUDGETS_EDIT)


def _base(user: ConsoleUser) -> dict[str, Any]:
    return {
        "csrf": user.csrf,
        "is_operator": user.is_operator,
        "active": "budgets",
        "can_edit": _can_edit(user),
        "fresh_key": lambda: secrets.token_urlsafe(24),
        "period_names": PERIODS,
        "status_names": STATUS,
    }


@asynccontextmanager
async def _session(request: Request, user: ConsoleUser) -> AsyncIterator[AsyncSession]:
    p = user.principal
    if p.household_id is None:  # every caller checked; never reached
        raise ValueError("console user has no household")
    async with household_scope(
        request.app.state.session_factory, p.household_id, user_id=p.user_id
    ) as session:
        yield session


def _refused(user: ConsoleUser, message: str, back: str, code: int) -> HTMLResponse:
    return render(
        "ledger_problem.html", status_code=code, message=message, back=back, **_base(user)
    )


def _see(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=status.HTTP_303_SEE_OTHER)


async def _act(
    request: Request,
    user: ConsoleUser,
    work: Callable[[budgets.Desk, FormData], Awaitable[object]],
    back: str,
) -> Response:
    """Run one change once per form (its idempotency key), then go to `back`."""
    p = user.principal
    if p.household_id is None:
        return _see("/console")
    if not _can_edit(user):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "permission_denied", "message": "your role may not change budgets"},
        )
    form = await request.form()
    now = user.deps.clock.now()
    try:
        async with _session(request, user) as session:
            made = desk(session, actor=f"user:{p.user_id}", now=now)

            async def handler() -> object:
                await work(made, form)
                return {}

            sent = sorted((k, str(v)) for k, v in form.multi_items() if k != "csrf_token")
            await run_once(
                session,
                user_id=p.user_id,
                key=str(form.get("idempotency_key") or "") or None,
                fingerprint=request_hash("POST", request.url.path, {"form": sent}),
                now=now,
                status_code=200,
                handler=handler,
            )
    except budgets.PlanningError as exc:
        return _refused(user, str(exc), back, exc.status)
    except IdempotencyKeyInvalidError, IdempotencyKeyMismatchError:
        return _refused(user, "This form was already sent. Reload the page.", back, 409)
    return _see(back)


# ───────────── reading a form


def _text(form: FormData, name: str) -> str:
    return str(form.get(name) or "").strip()


def _date(form: FormData, name: str) -> date | None:
    value = _text(form, name)
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        raise budgets.InvalidBudgetError("dates look like 2027-01-31") from None


def _number(value: str, what: str) -> int:
    if not value.isdecimal():
        raise budgets.InvalidBudgetError(f"{what} is a whole number")
    return int(value)


def _uuid(value: str, what: str) -> UUID:
    try:
        return UUID(value)
    except ValueError:
        raise budgets.InvalidBudgetError(f"choose a {what}") from None


def _carry(rollover: str, cap: Money | None) -> engine.Carry:
    try:
        return engine.Carry(engine.Rollover(rollover or "none"), cap)
    except ValueError:
        raise budgets.InvalidBudgetError("choose what rolls over") from None


async def _draft(made: budgets.Desk, form: FormData) -> budgets.PlanDraft:
    base = await made.read.ledger.base_currency()

    def money(value: str) -> Money:
        try:
            return Money.of(value, base)
        except MoneyError, TypeError, ValueError:
            raise budgets.InvalidBudgetError("amounts are plain numbers like 500.00") from None

    def maybe(value: str) -> Money | None:
        return money(value) if value else None

    def words(name: str) -> frozenset[str]:
        return frozenset(t for t in (x.strip() for x in _text(form, name).split(",")) if t)

    lines: list[budgets.LineDraft] = []
    for n in range(_number(_text(form, "slots") or "0", "slots")):
        planned = _text(form, f"planned_{n}")
        if not planned:  # an emptied amount removes the line
            continue
        line_id = _text(form, f"line_{n}")
        lines.append(
            budgets.LineDraft(
                tuple(_uuid(str(c), "category") for c in form.getlist(f"categories_{n}") if str(c)),
                money(planned),
                _uuid(line_id, "line") if line_id else None,
                _text(form, f"name_{n}") or None,
                _carry(_text(form, f"rollover_{n}"), maybe(_text(form, f"cap_{n}"))),
            )
        )
    marks = [x.strip() for x in _text(form, "thresholds").split(",") if x.strip()]
    return budgets.PlanDraft(
        total=money(_text(form, "total")),
        lines=tuple(lines),
        filter=engine.Filter(
            account_ids=frozenset(_uuid(str(a), "account") for a in form.getlist("accounts")),
            tags=words("tags"),
            merchant_keys=words("merchants"),
            without_tags=words("without_tags"),
            business="business" in form,
            by_hand="by_hand" in form,
        ),
        thresholds=tuple(_number(m, "a threshold") for m in marks),
        rest=_carry(_text(form, "rest_rollover"), maybe(_text(form, "rest_cap"))),
    )


def _choices(rows: list[CategoryRow]) -> list[tuple[str, list[CategoryRow]]]:
    """Categories a budget can cover, by group, each under its parent."""
    names = {c.category_id: c.name for c in rows}
    groups: dict[str, list[CategoryRow]] = {}
    for c in sorted(rows, key=lambda c: (c.group, names.get(c.parent_id or c.category_id, ""),
                                         c.parent_id is not None, c.name)):  # fmt: skip
        if not c.archived and c.group not in budgets.NEVER:
            groups.setdefault(c.group, []).append(c)
    everyday = ("essential", "discretionary")
    return sorted(groups.items(), key=lambda g: (g[0] not in everyday, g[0] == "business"))


# ───────────── pages


async def _options(read: budgets.Reader, chosen: Collection[UUID] = ()) -> dict[str, Any]:
    """`chosen`: accounts the plan already has; one closed since must not drop out of the form."""
    rows = await read.ledger.categories()
    offered = await read.ledger.shared_accounts() | set(chosen)
    accounts = {a: n for a, n in (await read.ledger.account_names()).items() if a in offered}
    names = {c.category_id: c.name for c in rows}
    return {
        "category_names": names,
        "category_list": lambda ids: ", ".join(sorted(names.get(c, "?") for c in ids)),
        "choices": _choices(rows),
        "accounts": sorted(accounts.items(), key=lambda a: a[1]),
        "blank_lines": BLANK_LINES,
        "today": read.today,
    }


@router.get("/budgets")
async def budgets_page(
    request: Request, user: User, archived: Annotated[bool, Query()] = False
) -> HTMLResponse:
    if user.principal.household_id is None:
        return render("no_household.html", **_base(user))
    async with _session(request, user) as session:
        read = reader(session, user.deps.clock.now())
        found = await budgets.overview(read, archived=archived)
        usual = (await budgets.suggestions(read)).value
        options = await _options(read)
    return render(
        "budgets.html", views=found, usual=usual, archived=archived, **options, **_base(user)
    )


@router.post("/budgets")
async def create_budget(request: Request, user: User) -> Response:
    async def work(made: budgets.Desk, form: FormData) -> None:
        start = _date(form, "start_on")
        if start is None:
            raise budgets.InvalidBudgetError("choose the first day")
        second = _text(form, "second_day")
        kind = _text(form, "period_type")
        if kind not in PERIODS:
            raise budgets.InvalidBudgetError("choose how often the budget repeats")
        schedule = schedule_of(
            kind, start, _date(form, "end_on"),
            _number(second, "the second day") if second else None,
        )  # fmt: skip
        await budgets.create(
            made, _text(form, "name"), schedule, await _draft(made, form),
            on_home="on_home" in form,
        )  # fmt: skip

    return await _act(request, user, work, "/console/budgets")


@router.get("/budgets/{budget_id}")
async def budget_page(
    request: Request,
    user: User,
    budget_id: UUID,
    on: Annotated[date | None, Query()] = None,
    line: Annotated[UUID | Literal["rest"] | None, Query()] = None,
) -> HTMLResponse:
    if user.principal.household_id is None:
        return render("no_household.html", **_base(user))
    async with _session(request, user) as session:
        read = reader(session, user.deps.clock.now())
        try:
            found = await budgets.view(read, budget_id, on=on)
            past = await budgets.history(read, budget_id)
            counted = await budgets.transactions(read, budget_id, on=on, line=line)
        except budgets.PlanningError as exc:
            return _refused(user, str(exc), "/console/budgets", exc.status)
        ids = [c.txn_id for c in counted[:SHOWN]]
        rows = {t.txn_id: t for t in await SqlSearchStore(session).found(ids)}
        options = await _options(read, found.account_ids)
    return render(
        "budget_detail.html",
        b=found.budget,
        v=found.view,
        unconverted=found.unconverted,
        past=past.result.value,
        counted=[(c, rows[c.txn_id]) for c in counted[:SHOWN]],
        counted_total=len(counted),
        on=on,
        line=line,
        **options,
        **_base(user),
    )


@router.post("/budgets/{budget_id}/plan")
async def change_plan(request: Request, user: User, budget_id: UUID) -> Response:
    async def work(made: budgets.Desk, form: FormData) -> None:
        ways: dict[str, budgets.Applies] = {
            "this_period_only": "this_period_only",
            "from_this_period": "from_this_period",
            "from_next_period": "from_next_period",
        }
        applies = ways.get(_text(form, "applies"))
        if applies is None:
            raise budgets.InvalidBudgetError("choose when the change applies")
        await budgets.change_plan(
            made, budget_id, await _draft(made, form), applies=applies,
            expected_version=_number(_text(form, "version"), "the version"),
        )  # fmt: skip

    return await _act(request, user, work, f"/console/budgets/{budget_id}")


@router.post("/budgets/{budget_id}/settings")
async def change_settings(request: Request, user: User, budget_id: UUID) -> Response:
    async def work(made: budgets.Desk, form: FormData) -> None:
        archived = "archived" in form
        await budgets.update(
            made, budget_id, name=_text(form, "name"), archived=archived,
            on_home="on_home" in form and not archived,
        )  # fmt: skip

    return await _act(request, user, work, f"/console/budgets/{budget_id}")


@router.post("/budgets/{budget_id}/picks/{txn_id}/{choice}")
async def pick(
    request: Request, user: User, budget_id: UUID, txn_id: UUID, choice: str
) -> Response:
    """From a transaction's page or a budget's list; both go back to the transaction."""

    async def work(made: budgets.Desk, form: FormData) -> None:
        if choice == "reset":
            await budgets.unpick(made, budget_id, txn_id)
        elif choice in {"add", "remove"}:
            added = choice == "add"
            when = _date(form, "count_on") if added else None
            await budgets.pick(made, budget_id, txn_id, engine.Pick(added, when))
        else:
            raise budgets.NotFoundError("no such choice")

    return await _act(request, user, work, f"/console/transactions/{txn_id}")
