"""Operator pages: health, jobs (with Retry and Cancel) and the system audit chain
(docs/specs/M0.8.md §3.3-§3.6).

Reads run as the read-only `dg_ops` role; Retry and Cancel as `dg_jobctl`, which can only call
the two audited database functions. Each page view is itself audited on the system chain.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.application.audit import verify
from dollarguru.contexts.platform.application.ops import JOB_STATUSES, AuditFilter, JobFilter
from dollarguru.contexts.platform.domain.ops_health import evaluate, overall
from dollarguru.contexts.platform.infrastructure.audit_store import SqlAuditStore
from dollarguru.contexts.platform.infrastructure.ops_read import (
    SqlAuditReader,
    SqlJobControl,
    SqlOpsReader,
)
from dollarguru.db.engine import SessionFactory
from dollarguru.db.schema import HEAD_REVISION
from dollarguru.db.session import system_scope
from dollarguru.entrypoints.http.console_ui.security import ConsoleUser, Operator, render
from dollarguru.entrypoints.http.wiring import SqlRecorder

router = APIRouter(prefix="/console/ops", include_in_schema=False)


def _factory(request: Request, name: str) -> SessionFactory:
    factory: SessionFactory | None = getattr(request.app.state, name, None)
    if factory is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            {"code": "ops_unavailable", "message": "operator pages are not configured"},
        )
    return factory


@asynccontextmanager
async def _ops(request: Request) -> AsyncIterator[AsyncSession]:
    """A read-only dg_ops transaction with no household set."""
    async with system_scope(_factory(request, "ops_sessions")) as session:
        yield session


async def _audit_view(request: Request, user: ConsoleUser, page: str) -> None:
    """Operator access is itself on the record (system chain, written as dg_app)."""
    async with system_scope(request.app.state.session_factory) as session:
        await SqlRecorder(session).audit(
            actor=f"user:{user.principal.user_id}",
            action="ops.view",
            target_kind="console_page",
            target_id=page,
        )


def _base(user: ConsoleUser, active: str) -> dict[str, Any]:
    return {"csrf": user.csrf, "is_operator": True, "active": active}


# For the other operator page modules (M1.1 sync panel and institution notices).
audit_view = _audit_view
ops_factory = _factory
ops_session = _ops


@router.get("/health")
async def health(
    request: Request, user: Operator, fragment: Annotated[bool, Query()] = False
) -> HTMLResponse:
    now = user.deps.clock.now()
    async with _ops(request) as session:
        snapshot = await SqlOpsReader(session).health_snapshot(HEAD_REVISION, now)
    checks = evaluate(snapshot, now, now.date())
    context = {"checks": checks, "overall": overall(checks), "checked_at": now}
    if fragment:
        return render("fragments/health.html", **context)
    await _audit_view(request, user, "health")
    return render("health.html", **context, **_base(user, "health"))


@router.get("/jobs")
async def jobs(
    request: Request,
    user: Operator,
    status_: Annotated[str | None, Query(alias="status", max_length=20)] = None,
    queue: Annotated[str | None, Query(max_length=128)] = None,
    task: Annotated[str | None, Query(max_length=128)] = None,
    before: Annotated[int | None, Query(ge=1)] = None,
) -> HTMLResponse:
    if status_ and status_ not in JOB_STATUSES:
        status_ = None
    flt = JobFilter(
        status=status_ or None, queue=queue or None, task=task or None, before_id=before
    )
    async with _ops(request) as session:
        view = await SqlOpsReader(session).jobs(flt, user.deps.clock.now())
    await _audit_view(request, user, "jobs")
    return render("jobs.html", view=view, flt=flt, statuses=JOB_STATUSES, **_base(user, "jobs"))


async def _job_action(
    request: Request, user: ConsoleUser, job_id: int, action: str
) -> HTMLResponse:
    actor = f"user:{user.principal.user_id}"
    async with system_scope(_factory(request, "jobctl_sessions")) as session:
        control = SqlJobControl(session)
        done = await (
            control.retry(job_id, actor) if action == "retry" else control.cancel(job_id, actor)
        )
    return render(
        "fragments/job_action.html",
        status_code=status.HTTP_200_OK if done else status.HTTP_409_CONFLICT,
        job_id=job_id,
        action=action,
        done=done,
    )


@router.post("/jobs/{job_id}/retry")
async def retry_job(request: Request, user: Operator, job_id: int) -> HTMLResponse:
    return await _job_action(request, user, job_id, "retry")


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(request: Request, user: Operator, job_id: int) -> HTMLResponse:
    return await _job_action(request, user, job_id, "cancel")


@router.get("/audit")
async def system_audit(
    request: Request,
    user: Operator,
    action: Annotated[str | None, Query(max_length=100)] = None,
    actor: Annotated[str | None, Query(max_length=100)] = None,
    target_kind: Annotated[str | None, Query(max_length=100)] = None,
    before: Annotated[int | None, Query(ge=1)] = None,
) -> HTMLResponse:
    flt = AuditFilter(
        action=action or None, actor=actor or None, target_kind=target_kind or None,
        before_id=before,
    )  # fmt: skip
    async with _ops(request) as session:
        page = await SqlAuditReader(session).page(flt)
    await _audit_view(request, user, "audit")
    return render(
        "audit.html", page=page, flt=flt, scope="system", verify_url="/console/ops/audit/verify",
        base_url="/console/ops/audit", **_base(user, "ops-audit"),
    )  # fmt: skip


@router.post("/audit/verify")
async def system_audit_verify(request: Request, user: Operator) -> HTMLResponse:
    async with _ops(request) as session:
        check = await verify(SqlAuditStore(session))
    return render("fragments/chain.html", check=check, checked_at=user.deps.clock.now())
