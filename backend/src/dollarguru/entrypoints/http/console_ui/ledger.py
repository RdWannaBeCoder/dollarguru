"""Console pages for M1.8 (docs/specs/M1.8.md §3.8): transactions, review, rules, activity and
your own categories, in the session's household as dg_app.

They call the same services as /v1. Reading needs `household.read`; the forms show, and their
handlers work, only for members with `transactions.edit`. A refused change answers with a page
that says why and leads back.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import FormData

from dollarguru.contexts.connectivity.application import entries
from dollarguru.contexts.identity.domain.roles import Permission, Role, allows
from dollarguru.contexts.ledger.application import (
    edits,
    pairing,
    review,
    rulebook,
    search,
    taxonomy,
)
from dollarguru.contexts.ledger.application.accounts import InvalidInputError, LedgerError
from dollarguru.contexts.ledger.application.classification import CategoryRow
from dollarguru.contexts.ledger.application.desk import Categories, Desk
from dollarguru.contexts.ledger.application.versions import Split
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
from dollarguru.entrypoints import planning
from dollarguru.entrypoints.connectivity import SqlWorkspace
from dollarguru.entrypoints.http.console_ui.security import ConsoleUser, User, render
from dollarguru.entrypoints.ledger import desk as make_desk

router = APIRouter(prefix="/console", include_in_schema=False)

type LedgerDesk = Desk[SqlSearchStore]

PAGE = 50
SPLIT_LINES = 5
_YES_NO = {"yes": True, "no": False}


def _can_edit(user: ConsoleUser) -> bool:
    role = user.principal.role
    return role is not None and allows(Role(role), Permission.TRANSACTIONS_EDIT)


def _base(user: ConsoleUser, active: str) -> dict[str, Any]:
    return {
        "csrf": user.csrf,
        "is_operator": user.is_operator,
        "active": active,
        "can_edit": _can_edit(user),
        "fresh_key": lambda: secrets.token_urlsafe(24),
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
        "ledger_problem.html", status_code=code, message=message, back=back, **_base(user, "")
    )


def _see(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=status.HTTP_303_SEE_OTHER)


async def _act(
    request: Request,
    user: ConsoleUser,
    work: Callable[[LedgerDesk, FormData], Awaitable[object]],
    back: str,
    *,
    own_accounts: bool = False,
) -> Response:
    """Run one change once per form (its idempotency key), then go to `back`. `own_accounts`:
    any member may, and the service decides whose account it is."""
    p = user.principal
    if p.household_id is None:
        return _see("/console")
    if not (own_accounts or _can_edit(user)):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "permission_denied", "message": "your role may not change transactions"},
        )
    form = await request.form()
    household = p.household_id
    now = user.deps.clock.now()
    try:
        async with _session(request, user) as session:
            desk = make_desk(session, household, actor=f"user:{p.user_id}", now=now)

            async def handler() -> object:
                await work(desk, form)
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
    except LedgerError as exc:
        return _refused(user, str(exc), back, exc.status)
    except IdempotencyKeyInvalidError, IdempotencyKeyMismatchError:
        return _refused(user, "This form was already sent. Reload the page.", back, 409)
    return _see(back)


# ───────────── reading a form


def _text(form: FormData | Mapping[str, Any], name: str) -> str:
    return str(form.get(name) or "").strip()


def _uuid(form: FormData, name: str) -> UUID:
    try:
        return UUID(_text(form, name))
    except ValueError:
        raise InvalidInputError(f"choose a {name.replace('_id', '')}") from None


def _money(value: str, like: Money) -> Money:
    try:
        return Money.from_json({"amount": value, "currency": like.currency.code})
    except KeyError, MoneyError, ValueError:
        raise InvalidInputError("amounts are plain numbers like -12.50") from None


def _size(value: str | None) -> Decimal | None:
    try:
        amount = Decimal(value) if value and value.strip() else None
    except InvalidOperation:
        return None
    return amount if amount is None or (amount.is_finite() and amount >= 0) else None


def _date(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _tags(value: str) -> tuple[str, ...]:
    return tuple(t for t in (x.strip() for x in value.split(",")) if t)


def _choices(categories: Categories) -> list[tuple[str, list[CategoryRow]]]:
    """Usable categories by group, for a <select>."""
    groups: dict[str, list[CategoryRow]] = {}
    for c in sorted(categories.rows.values(), key=lambda c: (c.group, c.name)):
        if not c.archived:
            groups.setdefault(c.group, []).append(c)
    return list(groups.items())


# ───────────── transactions


@router.get("/transactions")
async def transactions_page(  # noqa: PLR0913 - one parameter per filter
    *,
    request: Request,
    user: User,
    q: Annotated[str, Query(max_length=200)] = "",
    account: Annotated[str, Query(max_length=36)] = "",
    category: Annotated[str, Query(max_length=36)] = "",
    view: Literal["all", "review", "income", "transfers"] = "all",
    first: Annotated[str, Query(max_length=10)] = "",
    last: Annotated[str, Query(max_length=10)] = "",
    tag: Annotated[str, Query(max_length=40)] = "",
    merchant: Annotated[str, Query(max_length=200)] = "",
    before: Annotated[str, Query(max_length=60)] = "",
) -> HTMLResponse:
    if user.principal.household_id is None:
        return render("no_household.html", **_base(user, "transactions"))
    asked = {"q": q, "account": account, "category": category, "view": view, "first": first,
             "last": last, "tag": tag, "merchant": merchant}  # fmt: skip
    async with _session(request, user) as session:
        store = SqlSearchStore(session)
        categories, accounts = await Categories.load(store), await store.account_names()
        flt = search.Filter(
            text=q or None,
            first_day=_date(first),
            last_day=_date(last),
            account_ids=tuple(a for a in accounts if str(a) == account),
            category_ids=tuple(c for c in categories.rows if str(c) == category),
            tag=tag or None,
            merchant_key=merchant or None,
            view=view,
        )
        try:
            rows, cursor = await search.find(store, flt, before=before or None, limit=PAGE)
        except LedgerError as exc:
            return _refused(user, str(exc), "/console/transactions", exc.status)
    return render(
        "transactions.html",
        rows=rows,
        cursor=cursor,
        asked=asked,
        accounts=sorted(accounts.items(), key=lambda a: a[1]),
        choices=_choices(categories),
        **_base(user, "transactions"),
    )


@router.get("/transactions/{txn_id}")
async def transaction_page(request: Request, user: User, txn_id: UUID) -> HTMLResponse:
    if user.principal.household_id is None:
        return render("no_household.html", **_base(user, "transactions"))
    async with _session(request, user) as session:
        store = SqlSearchStore(session)
        try:
            found = await search.detail(store, txn_id)
        except LedgerError as exc:
            return _refused(user, str(exc), "/console/transactions", exc.status)
        versions = await search.history(store, txn_id)
        categories = await Categories.load(store)
        counts_in = await budgets.counting(planning.reader(session, user.deps.clock.now()), txn_id)
    return render(
        "transaction_detail.html",
        counts_in=counts_in,
        can_budget=allows(Role(user.principal.role or "viewer"), Permission.BUDGETS_EDIT),
        d=found,
        t=found.txn,
        versions=versions,
        choices=_choices(categories),
        split_lines=max(SPLIT_LINES, len(found.splits) + 1),
        **_base(user, "transactions"),
    )


def _change(form: FormData, amount: Money) -> edits.Change:
    """The three forms of the page: a category, splits, or note, tags and flags."""
    what = _text(form, "what")
    if what == "category":
        return edits.Change(category_id=_uuid(form, "category_id"))
    if what == "splits":
        lines = zip(
            form.getlist("split_category"),
            form.getlist("split_amount"),
            form.getlist("split_memo"),
            strict=False,
        )
        splits: list[Split] = []
        for category, value, memo in lines:
            if not str(value).strip():
                continue
            if not re.fullmatch(r"[0-9a-f-]{36}", str(category)):
                raise InvalidInputError("choose a category for every amount")
            minor = _money(str(value).strip(), amount).amount_minor
            splits.append(Split(UUID(str(category)), minor, memo=str(memo).strip()[:200] or None))
        return edits.Change(splits=tuple(splits))
    return edits.Change(
        tags=_tags(_text(form, "tags")),
        note=_text(form, "note"),
        excluded="excluded" in form,
        business="business" in form,
    )


@router.post("/transactions/{txn_id}/edit")
async def edit_transaction(request: Request, user: User, txn_id: UUID) -> Response:
    async def work(desk: LedgerDesk, form: FormData) -> None:
        version = _text(form, "version")
        rows = await desk.store.edit_rows([txn_id])
        if not rows or not version.isdecimal():
            raise InvalidInputError("reload the page and try again")
        change = _change(form, rows[0].amount)
        await edits.edit_transaction(desk, txn_id, change, expected_version=int(version))
        key = rows[0].merchant_key
        if change.category_id is not None and "similar" in form and key is not None:
            await edits.bulk_edit(desk, change.category_id, merchant_key=key)

    return await _act(request, user, work, f"/console/transactions/{txn_id}")


@router.post("/transactions/{txn_id}/correct")
async def correct_transaction(request: Request, user: User, txn_id: UUID) -> Response:
    """Correct a transaction someone typed in: a new row replaces it and takes its edits along."""
    p, back = user.principal, f"/console/transactions/{txn_id}"
    role = Role(p.role) if p.role else None
    if p.household_id is None or role is None or not allows(role, Permission.ACCOUNTS_MANAGE):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "permission_denied", "message": "your role may not manage accounts"},
        )
    form = await request.form()
    day = _date(_text(form, "posted_on"))
    ws: SqlWorkspace = request.app.state.connectivity
    try:
        if day is None:
            raise InvalidInputError("choose a date")
        async with _session(request, user) as session:
            [row] = await SqlSearchStore(session).found([txn_id]) or [None]
            if row is None:
                raise InvalidInputError("this transaction was already replaced or removed")
            new_id = await entries.correct_transaction(
                ws.on(session, p.household_id),
                p.household_id,
                txn_id,
                entries.ManualTxn(
                    row.account_id,
                    day,
                    _money(_text(form, "amount"), row.amount),
                    _text(form, "description"),
                    None,
                ),
                actor=f"user:{p.user_id}",
            )
    except LedgerError as exc:
        return _refused(user, str(exc), back, exc.status)
    return _see(f"/console/transactions/{new_id}")


# ───────────── review and transfers


@router.get("/review")
async def review_page(request: Request, user: User) -> HTMLResponse:
    if user.principal.household_id is None:
        return render("no_household.html", **_base(user, "review"))
    async with _session(request, user) as session:
        store = SqlSearchStore(session)
        queue = await review.queue(store)
        categories, accounts = await Categories.load(store), await store.account_names()
    return render(
        "review.html",
        queue=queue,
        accounts=accounts,
        choices=_choices(categories),
        **_base(user, "review"),
    )


@router.post("/review")
async def decide(request: Request, user: User) -> Response:
    async def work(desk: LedgerDesk, form: FormData) -> None:
        try:
            ids = [UUID(str(i)) for i in form.getlist("txn_id")]
        except ValueError:
            raise InvalidInputError("reload the page and try again") from None
        await review.decide(desk, ids, _uuid(form, "category_id"), always="always" in form)

    return await _act(request, user, work, "/console/review")


_BACK = re.compile(r"^/console/(review|activity|transactions/[0-9a-f-]{36})$")


@router.post("/transfers/{link_id}/{decision}")
async def transfer(
    request: Request, user: User, link_id: UUID, decision: Literal["confirm", "unlink"]
) -> Response:
    async def work(desk: LedgerDesk, form: FormData) -> None:
        del form
        if decision == "confirm":
            await pairing.confirm(desk, link_id)
        else:
            await pairing.unlink(desk, link_id)

    back = _text(await request.form(), "back")
    return await _act(request, user, work, back if _BACK.match(back) else "/console/review")


# ───────────── rules


def _rule_from(
    form: FormData, categories: Categories
) -> tuple[dict[str, object], dict[str, object]]:
    conditions: dict[str, object] = {}
    if merchant := _text(form, "merchant"):
        conditions["merchant"] = merchant
    if value := _text(form, "description"):
        conditions["description"] = {"op": _text(form, "op") or "contains", "value": value}
    if direction := _text(form, "direction"):
        conditions["direction"] = direction
    amount = {k: v for k in ("min", "max") if (v := _text(form, k))}
    if amount:
        conditions["amount"] = amount
    if account := _text(form, "account"):
        conditions["accounts"] = [account]
    actions: dict[str, object] = {k: True for k in ("transfer", "exclude", "business") if k in form}
    if _text(form, "category_id"):
        actions["set_category"] = categories.usable(_uuid(form, "category_id")).ref
    if tags := edits.clean_tags(_tags(_text(form, "tags"))):
        actions["add_tags"] = list(tags)
    return conditions, actions


async def _rules_page(
    request: Request, user: ConsoleUser, values: Mapping[str, Any], *, preview: bool = False
) -> HTMLResponse:
    if user.principal.household_id is None:
        return render("no_household.html", **_base(user, "rules"))
    async with _session(request, user) as session:
        store = SqlSearchStore(session)
        views = await rulebook.listing(store)
        categories, accounts = await Categories.load(store), await store.account_names()
        merchant = _text(values, "merchant")
        name = await store.merchant_name(merchant) if merchant else None
        shown = None
        if preview and isinstance(values, FormData):
            try:
                shown = await rulebook.preview(store, *_rule_from(values, categories))
            except LedgerError as exc:
                return _refused(user, str(exc), "/console/rules", exc.status)
    return render(
        "rules.html",
        proposals=[v for v in views if v.rule.status == "proposed"],
        rules=[v for v in views if v.rule.status != "proposed"],
        values=values,
        merchant_name=name,
        preview=shown,
        accounts=sorted(accounts.items(), key=lambda a: a[1]),
        choices=_choices(categories),
        **_base(user, "rules"),
    )


@router.get("/rules")
async def rules_page(
    request: Request,
    user: User,
    merchant: Annotated[str, Query(max_length=200)] = "",
    category: Annotated[str, Query(max_length=36)] = "",
) -> HTMLResponse:
    return await _rules_page(request, user, {"merchant": merchant, "category_id": category})


@router.post("/rules/preview")
async def preview_rule(request: Request, user: User) -> HTMLResponse:
    return await _rules_page(request, user, await request.form(), preview=True)


@router.post("/rules")
async def create_rule(request: Request, user: User) -> Response:
    async def work(desk: LedgerDesk, form: FormData) -> None:
        conditions, actions = _rule_from(form, await Categories.load(desk.store))
        await rulebook.create(
            desk, _text(form, "name") or None, conditions, actions, past="past" in form
        )

    return await _act(request, user, work, "/console/rules")


_STATUS = {
    "accept": rulebook.RulePatch(status="active", past=False),
    "accept-past": rulebook.RulePatch(status="active", past=True),
    "dismiss": rulebook.RulePatch(status="dismissed"),
    "enable": rulebook.RulePatch(status="active"),
    "disable": rulebook.RulePatch(status="disabled"),
}


@router.post("/rules/{rule_id}/{action}")
async def change_rule(
    request: Request,
    user: User,
    rule_id: UUID,
    action: Literal["accept", "accept-past", "dismiss", "enable", "disable", "up"],
) -> Response:
    async def work(desk: LedgerDesk, form: FormData) -> None:
        del form
        if action != "up":
            await rulebook.update(desk, rule_id, _STATUS[action])
            return
        order = [r.rule_id for r in await desk.store.rules() if r.status != "proposed"]
        if rule_id not in order:
            raise InvalidInputError("no such rule")
        at = order.index(rule_id)
        if at:
            order[at - 1], order[at] = order[at], order[at - 1]
            await rulebook.reorder(desk, order)

    return await _act(request, user, work, "/console/rules")


# ───────────── activity and undo


_ACTIONS = {
    "categorize": "Changed a category",
    "annotate": "Changed a note, tag or flag",
    "bulk_categorize": "Changed a category for several",
    "review": "Decided in Review",
    "undo": "Undid a change",
    "link_transfer": "Linked a transfer",
    "confirm_transfer": "Confirmed a transfer",
    "unlink_transfer": "Said it is not a transfer",
    "create_rule": "Made a rule",
    "change_rule": "Changed a rule",
    "accept_rule": "Accepted a proposed rule",
    "dismiss_rule": "Dismissed a proposed rule",
    "order_rules": "Changed the order of rules",
    "create_category": "Added a category",
    "change_category": "Changed a category's name or visibility",
    "exclude_from_ai": "Kept an account away from Claude",
    "include_in_ai": "Let Claude see an account again",
}


@router.get("/activity")
async def activity_page(
    request: Request,
    user: User,
    before: datetime | None = None,
    before_id: UUID | None = None,
) -> HTMLResponse:
    if user.principal.household_id is None:
        return render("no_household.html", **_base(user, "activity"))
    after = (before, before_id) if before and before.tzinfo and before_id else None
    async with _session(request, user) as session:
        rows = await SqlSearchStore(session).edits(after, PAGE + 1)
    return render(
        "activity.html",
        rows=[(e, _ACTIONS.get(e.action, e.action.replace("_", " ")), edits.undoable(e))
              for e in rows[:PAGE]],
        older=rows[PAGE - 1] if len(rows) > PAGE else None,
        **_base(user, "activity"),
    )  # fmt: skip


@router.post("/activity/{edit_id}/undo")
async def undo(request: Request, user: User, edit_id: UUID) -> Response:
    async def work(desk: LedgerDesk, form: FormData) -> None:
        del form
        await edits.undo(desk, edit_id)

    return await _act(request, user, work, "/console/activity")


# ───────────── categories and coverage


@router.get("/categories")
async def categories_page(request: Request, user: User) -> HTMLResponse:
    if user.principal.household_id is None:
        return render("no_household.html", **_base(user, "categories"))
    async with _session(request, user) as session:
        store = SqlSearchStore(session)
        categories = await Categories.load(store)
        counts = await store.step_counts()
        to_review = await store.review_count()
    rows = sorted(categories.rows.values(), key=lambda c: (c.group, c.name))
    return render(
        "categories.html",
        own=[c for c in rows if c.key is None],
        parents=[c for c in rows if c.parent_id is None and not c.archived],
        names={c.category_id: c.name for c in rows},
        groups=sorted(taxonomy.GROUPS),
        counts=_ordered(counts),
        total=sum(counts.values()),
        to_review=to_review,
        **_base(user, "categories"),
    )


_STEPS: Sequence[tuple[str, str]] = (
    ("person", "Chosen by you"),
    ("transfer", "Linked transfers"),
    ("rule", "Your rules"),
    ("wording", "The bank's wording"),
    ("merchant", "Known merchants"),
    ("provider", "Plaid's category (estimate)"),
    ("claude", "Claude's suggestion (to confirm)"),
    ("none", "Nothing recognized it"),
    ("waiting", "Not looked at yet"),
)


def _ordered(counts: Mapping[str, int]) -> list[tuple[str, int]]:
    return [(label, counts[step]) for step, label in _STEPS if counts.get(step)]


@router.post("/categories")
async def create_category(request: Request, user: User) -> Response:
    async def work(desk: LedgerDesk, form: FormData) -> None:
        parent = _uuid(form, "parent_id") if _text(form, "parent_id") else None
        group = None if parent else _text(form, "group") or None
        await taxonomy.create(desk, _text(form, "name"), parent_id=parent, group=group)

    return await _act(request, user, work, "/console/categories")


@router.post("/categories/{category_id}")
async def change_category(request: Request, user: User, category_id: UUID) -> Response:
    async def work(desk: LedgerDesk, form: FormData) -> None:
        await taxonomy.update(
            desk,
            category_id,
            name=_text(form, "name") or None,
            hidden=_YES_NO.get(_text(form, "hidden")),
        )

    return await _act(request, user, work, "/console/categories")
