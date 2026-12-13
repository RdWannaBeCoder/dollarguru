from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy.dialects import postgresql

from dollarguru.core.currency import CAD, JPY
from dollarguru.core.decimals import FX_RATE
from dollarguru.core.errors import DomainError
from dollarguru.db.columns import CurrencyType, MoneyAmount, ScaledDecimal
from dollarguru.db.settings import DatabaseSettings, libpq_url, sqlalchemy_url

PG = postgresql.dialect()  # type: ignore[no-untyped-call]


class TestUrls:
    @pytest.mark.parametrize(
        "url",
        ["postgresql://u:p@h/db", "postgres://u:p@h/db", "postgresql+psycopg://u:p@h/db"],
    )
    def test_driver_is_psycopg(self, url: str) -> None:
        assert sqlalchemy_url(url) == "postgresql+psycopg://u:p@h/db"
        assert libpq_url(url) == "postgresql://u:p@h/db"

    def test_other_schemes_are_refused(self) -> None:
        with pytest.raises(ValueError, match="postgresql"):
            sqlalchemy_url("mysql://u:p@h/db")

    def test_from_env(self) -> None:
        s = DatabaseSettings.from_env(
            {"DG_DATABASE_URL": "postgresql://a", "DG_DATABASE_URL_OWNER": "postgresql://o"}
        )
        assert (s.app_url, s.owner_url, s.dispatcher_url) == (
            "postgresql://a",
            "postgresql://o",
            None,
        )
        with pytest.raises(RuntimeError, match="DG_DATABASE_URL"):
            DatabaseSettings.from_env({})


class TestColumns:
    def test_currency_round_trip(self) -> None:
        t = CurrencyType()
        assert t.process_bind_param(CAD, PG) == "CAD"
        assert t.process_bind_param("JPY", PG) == "JPY"
        assert t.process_bind_param(None, PG) is None
        assert t.process_result_value("JPY", PG) == JPY
        assert t.process_result_value(None, PG) is None
        with pytest.raises(DomainError):
            t.process_bind_param("XXX", PG)

    def test_scaled_decimal_refuses_floats_and_overflow(self) -> None:
        t = ScaledDecimal(FX_RATE)
        assert t.process_bind_param(Decimal("1.365"), PG) == Decimal("1.365")
        assert t.process_bind_param("1.365", PG) == Decimal("1.365")
        assert t.process_bind_param(None, PG) is None
        with pytest.raises(TypeError, match="float"):
            t.process_bind_param(1.365, PG)
        with pytest.raises(DomainError):
            t.process_bind_param(Decimal("1.12345678901"), PG)  # 11 dp > scale 10

    @pytest.mark.parametrize("bad", [1.0, True, Decimal(1)])
    def test_money_amount_is_int_only(self, bad: object) -> None:
        with pytest.raises(TypeError, match="int"):
            MoneyAmount().process_bind_param(bad, PG)

    def test_money_amount_passes_ints(self) -> None:
        assert MoneyAmount().process_bind_param(-12_345, PG) == -12_345
        assert MoneyAmount().process_bind_param(None, PG) is None
