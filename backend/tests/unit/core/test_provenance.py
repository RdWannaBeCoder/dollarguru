from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from dollarguru.core.errors import NaiveDatetimeError, ProvenanceError
from dollarguru.core.provenance import Certainty, DataSource, Provenance, ProvenanceFields

DDL = Path(__file__).resolve().parents[4] / "docs" / "schema" / "001_core.sql"
EST = timezone(timedelta(hours=-5))
OBSERVED = datetime(2026, 12, 11, 9, 30, tzinfo=EST)
INGESTED = datetime(2026, 12, 11, 15, 0, tzinfo=UTC)
NAIVE = datetime(2026, 1, 1)  # noqa: DTZ001 - deliberately naive


def sql_enum(name: str) -> list[str]:
    match = re.search(rf"CREATE TYPE {name}\s+AS ENUM \(([^)]*)\)", DDL.read_text())
    assert match, f"enum {name} not found in {DDL}"
    return re.findall(r"'([^']+)'", match.group(1))


def test_enums_match_the_ddl() -> None:
    assert [s.value for s in DataSource] == sql_enum("data_source")
    assert [c.value for c in Certainty] == sql_enum("certainty")


def test_certainty_labels_follow_fr_288() -> None:
    assert Certainty.VERIFIED.label == "Verified"
    assert Certainty.REPORTED.label == "Verified"
    assert Certainty.ESTIMATED.label == "Estimate"
    assert Certainty.USER_ASSERTED.label == "User-entered"


class TestProvenance:
    def test_normalises_to_utc(self) -> None:
        p = Provenance(DataSource.PLAID, "txn_abc", OBSERVED, INGESTED, Certainty.REPORTED)
        assert p.observed_at == datetime(2026, 12, 11, 14, 30, tzinfo=UTC)
        assert p.observed_at.tzinfo is UTC

    def test_accepts_enum_values_as_strings(self) -> None:
        p = Provenance("plaid", "x", OBSERVED, INGESTED, "verified")  # type: ignore[arg-type]
        assert p.source is DataSource.PLAID
        assert p.certainty is Certainty.VERIFIED

    def test_unknown_enum_value(self) -> None:
        with pytest.raises(ValueError, match="mint"):
            Provenance("mint", "x", OBSERVED, INGESTED, Certainty.VERIFIED)  # type: ignore[arg-type]

    def test_naive_datetimes_rejected(self) -> None:
        with pytest.raises(NaiveDatetimeError):
            Provenance(DataSource.MANUAL, None, NAIVE, INGESTED, Certainty.USER_ASSERTED)

    @pytest.mark.parametrize("ref", [None, "", "   "])
    def test_source_ref_required_for_external_sources(self, ref: str | None) -> None:
        with pytest.raises(ProvenanceError):
            Provenance(DataSource.PLAID, ref, OBSERVED, INGESTED, Certainty.REPORTED)

    @pytest.mark.parametrize("source", [DataSource.MANUAL, DataSource.DERIVED])
    def test_source_ref_optional_for_manual_and_derived(self, source: DataSource) -> None:
        p = Provenance(source, "  ", OBSERVED, INGESTED, Certainty.USER_ASSERTED)
        assert p.source_ref is None

    def test_observed_after_ingested_is_allowed(self) -> None:
        # Provider clock skew: keep the record rather than lose it (M0.2 spec, Q5).
        p = Provenance(
            DataSource.PLAID, "x", INGESTED + timedelta(minutes=2), INGESTED, Certainty.REPORTED
        )
        assert p.observed_at > p.ingested_at


class Dto(ProvenanceFields):
    note: str


class TestProvenanceFields:
    def test_validates_and_converts(self) -> None:
        dto = Dto.model_validate(
            {
                "note": "x",
                "source": "file_import",
                "source_ref": "sha256:abc",
                "observed_at": "2026-12-11T09:30:00-05:00",
                "ingested_at": "2026-12-11T15:00:00Z",
                "certainty": "reported",
            }
        )
        assert dto.observed_at == datetime(2026, 12, 11, 14, 30, tzinfo=UTC)
        assert dto.provenance() == Provenance(
            DataSource.FILE_IMPORT, "sha256:abc", OBSERVED, INGESTED, Certainty.REPORTED
        )

    def test_naive_timestamp_is_a_validation_error(self) -> None:
        with pytest.raises(ValidationError):
            Dto(
                note="x",
                source=DataSource.MANUAL,
                observed_at=NAIVE,
                ingested_at=INGESTED,
                certainty=Certainty.ESTIMATED,
            )
        with pytest.raises(ValidationError):
            Dto(
                note="x",
                source=DataSource.MANUAL,
                observed_at=INGESTED,
                ingested_at=NAIVE,
                certainty=Certainty.ESTIMATED,
            )

    def test_missing_source_ref_is_a_validation_error(self) -> None:
        with pytest.raises(ValidationError):
            Dto(
                note="x",
                source=DataSource.PLAID,
                observed_at=OBSERVED,
                ingested_at=INGESTED,
                certainty=Certainty.REPORTED,
            )
