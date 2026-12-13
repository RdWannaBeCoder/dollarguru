"""Provenance for every financial fact (CLAUDE.md non-negotiable 5, ADR-005, NFR-032).

`DataSource` and `Certainty` mirror the `data_source` and `certainty` enums in
docs/schema/001_core.sql; a test parses the SQL so the two cannot drift.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, model_validator

from dollarguru.core.clock import ensure_utc
from dollarguru.core.errors import ProvenanceError


class DataSource(StrEnum):
    PLAID = "plaid"
    QUESTRADE_API = "questrade_api"
    WEALTHSIMPLE = "wealthsimple"
    FILE_IMPORT = "file_import"
    EMAIL = "email"
    WALLET_TAP = "wallet_tap"  # Apple Wallet tap signal (ADR-022)
    DOCUMENT = "document"
    MANUAL = "manual"
    DERIVED = "derived"
    FLINKS = "flinks"
    SNAPTRADE = "snaptrade"
    FINANCEKIT = "financekit"


# Sources that have no external record to point at, so `source_ref` may be empty.
SOURCES_WITHOUT_REF = frozenset({DataSource.MANUAL, DataSource.DERIVED})


class Certainty(StrEnum):
    VERIFIED = "verified"
    REPORTED = "reported"
    ESTIMATED = "estimated"
    USER_ASSERTED = "user_asserted"

    @property
    def label(self) -> str:
        """FR-288 display label. Synced (`reported`) data is shown as Verified, per the PRD."""
        return _LABELS[self]


_LABELS: dict[Certainty, str] = {
    Certainty.VERIFIED: "Verified",
    Certainty.REPORTED: "Verified",
    Certainty.ESTIMATED: "Estimate",
    Certainty.USER_ASSERTED: "User-entered",
}


def _check_ref(source: DataSource, source_ref: str | None) -> str | None:
    if source_ref is not None and not source_ref.strip():
        source_ref = None
    if source_ref is None and source not in SOURCES_WITHOUT_REF:
        raise ProvenanceError(f"source_ref is required for source {source.value!r}")
    return source_ref


@dataclass(frozen=True, slots=True)
class Provenance:
    """Where a fact came from, when it was observed and ingested, and how sure we are.

    `observed_at` may be later than `ingested_at`: provider clocks drift, and rejecting the
    record would lose data. Both are stored in UTC.
    """

    source: DataSource
    source_ref: str | None
    observed_at: datetime
    ingested_at: datetime
    certainty: Certainty

    def __post_init__(self) -> None:
        object.__setattr__(self, "source", DataSource(self.source))
        object.__setattr__(self, "certainty", Certainty(self.certainty))
        object.__setattr__(self, "source_ref", _check_ref(self.source, self.source_ref))
        object.__setattr__(self, "observed_at", ensure_utc(self.observed_at, "observed_at"))
        object.__setattr__(self, "ingested_at", ensure_utc(self.ingested_at, "ingested_at"))


def _utc_observed(value: datetime) -> datetime:
    return ensure_utc(value, "observed_at")


def _utc_ingested(value: datetime) -> datetime:
    return ensure_utc(value, "ingested_at")


class ProvenanceFields(BaseModel):
    """Pydantic mixin giving a DTO the five provenance fields with the same rules."""

    model_config = ConfigDict(frozen=True)

    source: DataSource
    source_ref: str | None = None
    observed_at: Annotated[datetime, AfterValidator(_utc_observed)]
    ingested_at: Annotated[datetime, AfterValidator(_utc_ingested)]
    certainty: Certainty

    @model_validator(mode="after")
    def _source_ref_required(self) -> ProvenanceFields:
        _check_ref(self.source, self.source_ref)
        return self

    def provenance(self) -> Provenance:
        return Provenance(
            self.source, self.source_ref, self.observed_at, self.ingested_at, self.certainty
        )
