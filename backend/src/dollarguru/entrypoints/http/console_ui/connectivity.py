"""Console pages for M1.1 (docs/specs/M1.1.md §8).

- Household > Connections: the Health Center with Sync now and Disconnect, duplicate review,
  link suggestions and data-quality findings. Runs as dg_app in the session's household, with
  the same services and role rules as the app's API.
- Ops > Sync: counts of connectivity jobs, the last scheduler run and the /v1/sync compaction
  horizon. System data only (dg_ops), as M0.8 decided for operators.
- Ops > Institution notices: post and end notices through dg_jobctl's two audited functions.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlalchemy import text

from dollarguru.contexts.connectivity.application import health
from dollarguru.contexts.connectivity.domain import plaid as plaid_wire
from dollarguru.contexts.identity.domain.roles import Permission, Role, allows
from dollarguru.db.session import household_scope, system_scope
from dollarguru.entrypoints.connectivity import BoundWorkspace, SqlWorkspace
from dollarguru.entrypoints.http.console_ui.forms import Field, FormSpec, FormState, parse
from dollarguru.entrypoints.http.console_ui.ops import audit_view, ops_factory, ops_session
from dollarguru.entrypoints.http.console_ui.security import ConsoleUser, Operator, User, render

router = APIRouter(prefix="/console", include_in_schema=False)

# ───────────── household > connections


def _workspace(request: Request) -> SqlWorkspace:
    ws: SqlWorkspace = request.app.state.connectivity
    return ws


def _can_manage(user: ConsoleUser) -> bool:
    role = user.principal.role
    return role is not None and allows(Role(role), Permission.ACCOUNTS_MANAGE)


def _base(user: ConsoleUser, active: str) -> dict[str, Any]:
    return {"csrf": user.csrf, "is_operator": user.is_operator, "active": active}


@router.get("/connections")
async def connections_page(request: Request, user: User) -> HTMLResponse:
    p = user.principal
    if p.household_id is None:
        return render("no_household.html", **_base(user, "connections"))
    ws = _workspace(request)
    async with household_scope(
        request.app.state.session_factory, p.household_id, user_id=p.user_id
    ) as session:
        bound = ws.on(session, p.household_id)
        center = await health.health_center(bound, p.household_id)
        accounts = {
            v.account.account_id: v for v in await health.accounts_overview(bound, p.household_id)
        }
        async with bound.tx(p.household_id) as tx:
            reviews = await tx.ledger.pending_reviews()
            findings = await tx.ledger.open_findings()
            suggestions = await tx.store.suggestions()
    # Optional Plaid products an Item turned out not to have (investments, liabilities).
    skipped = {
        v.connection.connection_id: plaid_wire.Cursor.load(v.connection.cursor).skip
        for v in center.connections
        if v.connection.adapter == "plaid"
    }
    return render(
        "connections.html",
        center=center,
        skipped=skipped,
        accounts=accounts,
        reviews=reviews,
        findings=findings,
        suggestions=suggestions,
        can_manage=_can_manage(user),
        **_base(user, "connections"),
    )


async def _act(
    request: Request,
    user: ConsoleUser,
    action: Callable[[BoundWorkspace, UUID, str], Awaitable[Any]],
) -> Response:
    p = user.principal
    if p.household_id is None:
        return RedirectResponse("/console/connections", status_code=status.HTTP_303_SEE_OTHER)
    if not _can_manage(user):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "permission_denied", "message": "your role may not manage accounts"},
        )
    async with household_scope(
        request.app.state.session_factory, p.household_id, user_id=p.user_id
    ) as session:
        try:
            await action(
                _workspace(request).on(session, p.household_id), p.household_id, f"user:{p.user_id}"
            )
        except health.RefreshTooSoonError as exc:
            seconds = max(1, int(exc.retry_after.total_seconds()))
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                {"code": "refresh_too_soon", "message": f"try again in {seconds} s"},
            ) from None
        except health.NotFoundError as exc:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, {"code": "not_found", "message": str(exc)}
            ) from None
        except health.ConnectivityError as exc:
            raise HTTPException(
                status.HTTP_409_CONFLICT, {"code": "conflict", "message": str(exc)}
            ) from None
    return RedirectResponse("/console/connections", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/connections/{connection_id}/refresh")
async def refresh(request: Request, user: User, connection_id: UUID) -> Response:
    return await _act(
        request,
        user,
        lambda ws, hh, actor: health.request_refresh(ws, hh, connection_id, actor=actor),
    )


@router.post("/accounts/{account_id}/confirm-type")
async def confirm_type(request: Request, user: User, account_id: UUID) -> Response:
    return await _act(
        request, user, lambda ws, hh, actor: health.confirm_type(ws, hh, account_id, actor=actor)
    )


@router.post("/connections/{connection_id}/disconnect")
async def disconnect(request: Request, user: User, connection_id: UUID) -> Response:
    return await _act(
        request, user, lambda ws, hh, actor: health.disconnect(ws, hh, connection_id, actor=actor)
    )


@router.post("/duplicates/{review_id}/{decision}")
async def duplicate(
    request: Request, user: User, review_id: UUID, decision: Literal["confirm", "dismiss"]
) -> Response:
    return await _act(
        request,
        user,
        lambda ws, hh, actor: health.decide_duplicate(
            ws, hh, review_id, confirm=decision == "confirm", actor=actor
        ),
    )


@router.post("/link-suggestions/{suggestion_id}/{decision}")
async def suggestion(
    request: Request, user: User, suggestion_id: UUID, decision: Literal["accept", "dismiss"]
) -> Response:
    return await _act(
        request,
        user,
        lambda ws, hh, actor: health.decide_suggestion(
            ws, hh, suggestion_id, accept=decision == "accept", actor=actor
        ),
    )


@router.post("/findings/{finding_id}/{decision}")
async def finding(
    request: Request, user: User, finding_id: UUID, decision: Literal["fix", "dismiss"]
) -> Response:
    return await _act(
        request,
        user,
        lambda ws, hh, actor: health.resolve_finding(
            ws, hh, finding_id, fix=decision == "fix", actor=actor
        ),
    )


# ───────────── ops > sync panel

_SYNC_JOBS = text(
    "SELECT task_name, status::text AS status, count(*) AS n FROM procrastinate_jobs "
    "WHERE task_name LIKE 'connectivity:%' GROUP BY 1, 2 ORDER BY 1, 2"
)
_LAST_SCHEDULE = text(
    "SELECT max(e.at) FROM procrastinate_jobs j JOIN procrastinate_events e ON e.job_id = j.id "
    "WHERE j.task_name = 'connectivity:schedule_syncs' AND e.type = 'succeeded'"
)
_HORIZON = text("SELECT compacted_below::text FROM sync_epoch")
# Statement imports and Claude reading this UTC month: totals only (M1.2 §8).
_IMPORTS = text(
    "SELECT format, status, coalesce(error_code, '') AS error_code, count(*) AS n "
    "FROM import_batch WHERE created_at >= date_trunc('month', now() AT TIME ZONE 'UTC') "
    "AT TIME ZONE 'UTC' GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
)
_LLM = text(
    "SELECT purpose, model, count(*) AS calls, coalesce(sum(input_tokens), 0) AS tokens_in, "
    "coalesce(sum(output_tokens), 0) AS tokens_out, coalesce(sum(cost_micros), 0) AS micros "
    "FROM llm_usage WHERE created_at >= date_trunc('month', now() AT TIME ZONE 'UTC') "
    "AT TIME ZONE 'UTC' GROUP BY 1, 2 ORDER BY 1, 2"
)


_PLAID_QUOTA = text(
    "SELECT environment, item_cap, items_created, worker_ready_at FROM provider_quota "
    "WHERE provider = 'plaid' ORDER BY environment"
)
_LINK_OUTCOMES = text(
    "SELECT mode, status, coalesce(error_code, '') AS error_code, count(*) AS n "
    "FROM link_session WHERE created_at >= now() - interval '7 days' "
    "GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
)
_LINK_ATTEMPTS = text(
    "SELECT created_at, status, coalesce(error_code, '') AS error_code, "
    "coalesce(exit_status, '') AS exit_status, "
    "coalesce(provider_session_id, '') AS provider_session_id, "
    "coalesce(provider_request_id, '') AS provider_request_id, events "
    "FROM link_session WHERE created_at >= now() - interval '7 days' "
    "ORDER BY created_at DESC LIMIT 10"
)
# How Plaid's optional calls (holdings, activity, liabilities) answered: codes, no household.
_PRODUCT_CALLS = text(
    "SELECT s.started_at, r.key AS product, r.value AS code FROM sync_run s, "
    "jsonb_each_text(s.product_results) r WHERE s.product_results IS NOT NULL "
    "AND s.started_at >= now() - interval '7 days' ORDER BY s.started_at DESC, r.key LIMIT 30"
)


@router.get("/ops/sync")
async def sync_panel(request: Request, user: Operator) -> HTMLResponse:
    async with ops_session(request) as session:
        jobs = [
            (r.task_name, r.status, int(r.n)) for r in (await session.execute(_SYNC_JOBS)).all()
        ]
        last_schedule = (await session.execute(_LAST_SCHEDULE)).scalar_one_or_none()
        horizon = (await session.execute(_HORIZON)).scalar_one_or_none()
        import_counts = [
            (r.format, r.status, r.error_code, int(r.n))
            for r in (await session.execute(_IMPORTS)).all()
        ]
        llm = [
            (r.purpose, r.model, int(r.calls), int(r.tokens_in), int(r.tokens_out), int(r.micros))
            for r in (await session.execute(_LLM)).all()
        ]
        plaid = [
            (r.environment, int(r.item_cap), int(r.items_created), r.worker_ready_at)
            for r in (await session.execute(_PLAID_QUOTA)).all()
        ]
        links = [
            (r.mode, r.status, r.error_code, int(r.n))
            for r in (await session.execute(_LINK_OUTCOMES)).all()
        ]
        attempts = (await session.execute(_LINK_ATTEMPTS)).all()
        calls = (await session.execute(_PRODUCT_CALLS)).all()
    await audit_view(request, user, "sync")
    return render(
        "ops_sync.html",
        jobs=jobs,
        last_schedule=last_schedule,
        horizon=horizon,
        import_counts=import_counts,
        llm=llm,
        llm_total=f"{sum(row[5] for row in llm) / 1_000_000:.2f}",
        plaid=plaid,
        links=links,
        attempts=attempts,
        calls=calls,
        **{"csrf": user.csrf, "is_operator": True, "active": "ops-sync"},
    )


# ───────────── ops > institution notices


class NoticeIn(BaseModel):
    institution_id: UUID
    severity: Literal["info", "warning", "urgent"]
    title: str = PydanticField(min_length=1, max_length=120)
    body: str = PydanticField(default="", max_length=2000)


def notice_spec(institutions: list[tuple[str, str]]) -> FormSpec:
    return FormSpec(
        "notice", "Post a notice", "/console/ops/notices", "Post notice", NoticeIn,
        [
            Field("institution_id", "Institution", kind="select", required=True,
                  choices=institutions),
            Field("severity", "Severity", kind="select", required=True,
                  choices=[("info", "Info"), ("warning", "Warning"), ("urgent", "Urgent")]),
            Field("title", "Title", required=True, max_length=120),
            Field("body", "Details", max_length=2000,
                  help="Shown to every household with an account at this institution."),
        ],
    )  # fmt: skip


_NOTICES = text(
    "SELECT n.id, i.name AS institution, n.severity::text AS severity, n.title, n.starts_at, "
    "n.ends_at FROM institution_notice n JOIN institution i ON i.id = n.institution_id "
    "ORDER BY (n.ends_at IS NULL) DESC, n.starts_at DESC LIMIT 100"
)
_INSTITUTIONS = text("SELECT id, name FROM institution ORDER BY name")


async def _notices_page(
    request: Request, user: ConsoleUser, state: FormState | None = None, status_code: int = 200
) -> HTMLResponse:
    async with ops_session(request) as session:
        notices = (await session.execute(_NOTICES)).all()
        institutions = [(str(r.id), r.name) for r in (await session.execute(_INSTITUTIONS)).all()]
    return render(
        "notices.html",
        status_code=status_code,
        notices=notices,
        form_state=state or FormState(notice_spec(institutions)),
        **{"csrf": user.csrf, "is_operator": True, "active": "ops-notices"},
    )


@router.get("/ops/notices")
async def notices_page(request: Request, user: Operator) -> HTMLResponse:
    await audit_view(request, user, "notices")
    return await _notices_page(request, user)


@router.post("/ops/notices")
async def post_notice(request: Request, user: Operator) -> Response:
    async with ops_session(request) as session:
        institutions = [(str(r.id), r.name) for r in (await session.execute(_INSTITUTIONS)).all()]
    spec = notice_spec(institutions)
    model, state = parse(spec, dict(await request.form()))
    if model is None or not isinstance(model, NoticeIn):
        return await _notices_page(request, user, state, status.HTTP_422_UNPROCESSABLE_CONTENT)
    async with system_scope(ops_factory(request, "jobctl_sessions")) as session:
        await session.execute(
            text(
                "SELECT ops_post_notice(CAST(:inst AS uuid), CAST(:sev AS severity), :title, "
                ":body, :actor)"
            ),
            {
                "inst": model.institution_id,
                "sev": model.severity,
                "title": model.title,
                "body": model.body,
                "actor": f"user:{user.principal.user_id}",
            },
        )
    return RedirectResponse("/console/ops/notices", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/ops/notices/{notice_id}/end")
async def end_notice(request: Request, user: Operator, notice_id: UUID) -> Response:
    async with system_scope(ops_factory(request, "jobctl_sessions")) as session:
        await session.execute(
            text("SELECT ops_end_notice(CAST(:id AS uuid), :actor)"),
            {"id": notice_id, "actor": f"user:{user.principal.user_id}"},
        )
    return RedirectResponse("/console/ops/notices", status_code=status.HTTP_303_SEE_OTHER)
