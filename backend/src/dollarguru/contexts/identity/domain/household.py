"""Household, Person and Consent rules (docs/01 §3; NFR-010, NFR-013)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from dollarguru.contexts.identity.domain.errors import (
    ConsentActiveError,
    HouseholdLimitError,
    InvalidInputError,
    SignupPausedError,
)

MAX_NAME = 200
EARLIEST_BIRTH_DATE = date(1900, 1, 1)


class Relationship(StrEnum):
    SELF = "self"
    PARTNER = "partner"
    CHILD = "child"
    OTHER = "other"


class ConsentKind(StrEnum):
    ACCOUNT_ACCESS = "account_access"
    AI_ACCESS = "ai_access"
    AI_MEMORY = "ai_memory"
    EMAIL_INGEST = "email_ingest"
    ADVISOR_SHARE = "advisor_share"
    # M1.8: unrecognized merchant descriptions may be sent to Claude for a suggested category.
    LLM_CATEGORIZATION = "llm_categorization"


# advisor_share comes with AccessGrants (Phase 4); the app cannot grant it yet.
GRANTABLE_KINDS = frozenset(ConsentKind) - {ConsentKind.ADVISOR_SHARE}


class SignupMode(StrEnum):
    OPEN = "open"
    PAUSED = "paused"  # incident switch: no new households until reopened


def clean_name(value: str, field: str = "name") -> str:
    name = " ".join(value.split())
    if not name or len(name) > MAX_NAME:
        raise InvalidInputError(f"{field} must be 1 to {MAX_NAME} characters")
    return name


def check_birth_date(value: date | None, today: date) -> date | None:
    if value is not None and not EARLIEST_BIRTH_DATE <= value <= today:
        raise InvalidInputError("birth_date must be between 1900-01-01 and today")
    return value


def check_can_create_household(mode: SignupMode, owned: int, limit: int) -> None:
    if mode is SignupMode.PAUSED:
        raise SignupPausedError("creating households is paused")
    if owned >= limit:
        raise HouseholdLimitError(f"a user may own at most {limit} households")


@dataclass(frozen=True, slots=True)
class ActiveConsent:
    person_id: str | None
    kind: ConsentKind


def check_can_grant(
    kind: ConsentKind, person_id: str | None, active: Iterable[ActiveConsent]
) -> None:
    if kind not in GRANTABLE_KINDS:
        raise InvalidInputError(f"consent {kind} cannot be granted in the app yet")
    if ActiveConsent(person_id, kind) in set(active):
        raise ConsentActiveError(f"{kind} is already granted for this person")
