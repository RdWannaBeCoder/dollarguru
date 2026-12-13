"""db/ package against a real database: scopes, column types and the ORM mapping helpers."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import ForeignKey, String, select, text
from sqlalchemy.exc import InvalidRequestError, StatementError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from dollarguru.core.currency import CAD
from dollarguru.core.decimals import FX_RATE
from dollarguru.core.ids import HouseholdId, UserId
from dollarguru.core.money import Money
from dollarguru.core.provenance import Certainty, DataSource
from dollarguru.db.columns import CurrencyType, ProvenanceColumns, ScaledDecimal, money_composite
from dollarguru.db.engine import SessionFactory, make_engine, make_session_factory
from dollarguru.db.session import household_scope, system_scope, user_scope
from support.db import Households, Urls, ids

pytestmark = pytest.mark.anyio


class Base(DeclarativeBase):
    pass


class Txn(ProvenanceColumns, Base):
    """A test-only mapping of part of `txn`; the ledger context maps it for real in M1."""

    __tablename__ = "txn"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    household_id: Mapped[uuid.UUID]
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("account.id"))
    amount: Mapped[Money] = money_composite("amount_minor", "currency")
    description_raw: Mapped[str] = mapped_column(String)
    dedupe_key: Mapped[str] = mapped_column(String)
    fx_rate: Mapped[Decimal | None] = mapped_column(ScaledDecimal(FX_RATE))
    orig_currency = mapped_column(CurrencyType())


class Account(Base):
    __tablename__ = "account"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)


@pytest.fixture
async def factory(urls: Urls) -> AsyncIterator[SessionFactory]:
    engine = make_engine(urls.app)
    yield make_session_factory(engine)
    await engine.dispose()


async def _count(factory: SessionFactory, scope: str, households: Households) -> int:
    hh, user = HouseholdId(households.a), None
    if scope == "household":
        cm = household_scope(factory, hh)
    elif scope == "user":
        cm = user_scope(factory, UserId(uuid.uuid4()))
    else:
        cm = system_scope(factory)
    del user
    async with cm as session:
        return int((await session.execute(text("SELECT count(*) FROM account"))).scalar_one())


async def test_only_a_household_scope_sees_household_rows(
    factory: SessionFactory, households: Households
) -> None:
    assert await _count(factory, "household", households) > 0
    assert await _count(factory, "user", households) == 0
    assert await _count(factory, "system", households) == 0


async def test_committing_early_cannot_escape_the_scope(
    factory: SessionFactory, households: Households
) -> None:
    """A second transaction would run without the household settings, so it is refused."""
    with pytest.raises(InvalidRequestError, match="closed transaction"):
        async with household_scope(factory, HouseholdId(households.a)) as session:
            await session.commit()
            await session.execute(text("SELECT count(*) FROM account"))


async def test_scope_does_not_leak_into_the_next_use_of_a_pooled_connection(
    urls: Urls, households: Households
) -> None:
    engine = make_engine(urls.app, pool_size=1)
    factory = make_session_factory(engine)
    async with household_scope(factory, HouseholdId(households.a)) as session:
        assert (await session.execute(text("SELECT count(*) FROM account"))).scalar_one() > 0
    async with factory() as session:
        assert (await session.execute(text("SELECT count(*) FROM account"))).scalar_one() == 0
    await engine.dispose()


async def test_money_and_provenance_round_trip(
    urls: Urls, factory: SessionFactory, households: Households
) -> None:
    account = ids(urls.admin, households.a)["account"]
    observed = datetime(2026, 12, 1, 14, 30, tzinfo=UTC)
    txn_id = uuid.uuid4()
    async with household_scope(factory, HouseholdId(households.a)) as session:
        session.add(
            Txn(
                id=txn_id,
                household_id=households.a,
                account_id=account,
                amount=Money(-12_345, CAD),
                description_raw="Test coffee",
                dedupe_key=f"test:{txn_id}",
                fx_rate=Decimal("1.3650000000"),
                source=DataSource.WALLET_TAP,
                source_ref="tap:abc",
                certainty=Certainty.REPORTED,
                observed_at=observed,
                ingested_at=observed,
            )
        )
    async with household_scope(factory, HouseholdId(households.a)) as session:
        txn = (await session.execute(select(Txn).where(Txn.id == txn_id))).scalar_one()
    assert txn.amount == Money(-12_345, CAD)
    assert txn.fx_rate == Decimal("1.3650000000")
    assert txn.provenance.source is DataSource.WALLET_TAP
    assert txn.provenance.observed_at == observed


async def test_floats_never_reach_the_database(
    urls: Urls, factory: SessionFactory, households: Households
) -> None:
    account = ids(urls.admin, households.a)["account"]
    with pytest.raises(StatementError, match="float"):
        async with household_scope(factory, HouseholdId(households.a)) as session:
            await session.execute(
                Txn.__table__.insert().values(  # type: ignore[attr-defined]
                    id=uuid.uuid4(),
                    household_id=households.a,
                    account_id=account,
                    amount_minor=-100,
                    currency=CAD,
                    description_raw="x",
                    dedupe_key="x",
                    fx_rate=1.365,
                    source=DataSource.MANUAL,
                    certainty=Certainty.USER_ASSERTED,
                    observed_at=datetime(2026, 12, 1, tzinfo=UTC),
                    ingested_at=datetime(2026, 12, 1, tzinfo=UTC),
                )
            )
