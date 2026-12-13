"""Read-only reference routes: FX rates, currencies, institutions, categories (spec §4.7).

Every route needs a signed-in principal (household session). Money-like values (rates) are
decimal strings, never JSON numbers (CLAUDE.md #1).
"""

from __future__ import annotations

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.application.fx import (
    FxRateUnavailableError,
    currency_registry,
    rate_on,
)
from dollarguru.contexts.platform.infrastructure.fx_store import SqlFxReadStore
from dollarguru.contexts.platform.infrastructure.reference_store import SqlReferenceStore
from dollarguru.core.clock import HOUSEHOLD_TZ_DEFAULT, Clock, SystemClock
from dollarguru.core.errors import MoneyError
from dollarguru.db.web import household_session
from dollarguru.entrypoints.http.auth import AUTH_ERRORS
from dollarguru.entrypoints.http.schemas import Problem

router = APIRouter(prefix="/v1", tags=["reference"], responses=AUTH_ERRORS)

type Session = Annotated[AsyncSession, Depends(household_session)]
_CURRENCY_CODE = r"^[A-Z]{3}$"


def clock(request: Request) -> Clock:
    """The app's clock (tests replace it with a FixedClock on app.state)."""
    return getattr(request.app.state, "clock", None) or SystemClock()


class FxRateOut(BaseModel):
    base: str
    quote: str
    rate: str
    as_of: date
    source: str
    source_refs: list[str]
    derived: bool


class CurrencyOut(BaseModel):
    code: str
    name: str
    minor_units: int


class InstitutionOut(BaseModel):
    id: UUID
    key: str
    name: str
    kind: str
    country: str
    website: str | None
    routing: list[str]


class CategoryOut(BaseModel):
    id: UUID
    key: str | None
    name: str
    group: str
    parent_id: UUID | None
    tax_hint: str | None
    system: bool
    archived: bool


@router.get(
    "/fx/rates",
    operation_id="getFxRate",
    responses={
        404: {"model": Problem, "description": "No Bank of Canada rate within 7 days of `on`"},
        422: {"model": Problem, "description": "Unknown currency"},
    },
)
async def get_fx_rate(
    session: Session,
    clk: Annotated[Clock, Depends(clock)],
    base: Annotated[str, Query(pattern=_CURRENCY_CODE)],
    quote: Annotated[str, Query(pattern=_CURRENCY_CODE)] = "CAD",
    on: date | None = None,
) -> FxRateOut:
    """1 `base` in `quote` per the Bank of Canada on `on` (default: today in Toronto), or the
    latest business day before it. Non-CAD pairs are crossed through CAD."""
    store = SqlFxReadStore(session)
    day = on or clk.today(HOUSEHOLD_TZ_DEFAULT)
    try:
        answer = await rate_on(store, await currency_registry(store), base, quote, day)
    except FxRateUnavailableError as exc:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, {"code": "fx_rate_unavailable", "message": str(exc)}
        ) from exc
    except MoneyError as exc:  # unknown currency
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"code": "unknown_currency", "message": str(exc)},
        ) from exc
    fx = answer.rate
    return FxRateOut(
        base=fx.base.code,
        quote=fx.quote.code,
        rate=format(fx.rate.normalize(), "f"),
        as_of=fx.as_of,
        source=fx.source.value,
        source_refs=list(answer.source_refs),
        derived=fx.is_derived,
    )


@router.get("/reference/currencies", operation_id="listCurrencies")
async def list_currencies(session: Session) -> list[CurrencyOut]:
    """System currencies with their ISO 4217 minor units."""
    rows = await SqlReferenceStore(session).currencies()
    return [CurrencyOut(code=r.code, name=r.name, minor_units=r.minor_units) for r in rows]


@router.get("/reference/institutions", operation_id="listInstitutions")
async def list_institutions(session: Session) -> list[InstitutionOut]:
    """Institutions and their preferred adapters (FR-010)."""
    rows = await SqlReferenceStore(session).institutions()
    return [
        InstitutionOut(
            id=r.id,
            key=r.key,
            name=r.name,
            kind=r.kind,
            country=r.country,
            website=r.website,
            routing=list(r.routing),
        )
        for r in rows
    ]


@router.get("/reference/categories", operation_id="listCategories")
async def list_categories(session: Session) -> list[CategoryOut]:
    """The system taxonomy plus this household's own categories (FR-020/021)."""
    rows = await SqlReferenceStore(session).categories()
    return [
        CategoryOut(
            id=r.id,
            key=r.key,
            name=r.name,
            group=r.group,
            parent_id=r.parent_id,
            tax_hint=r.tax_hint,
            system=r.system,
            archived=r.archived,
        )
        for r in rows
    ]
