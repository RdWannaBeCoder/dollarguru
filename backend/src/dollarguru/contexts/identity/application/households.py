"""Households, people and consents (docs/specs/M0.4.md §3.2; FR-080 partial, NFR-010/013).

Any signed-in user can create a household and becomes its owner; nothing here assumes a user
has only one. Joining by invitation is in `members.py` (M1.12).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

from dollarguru.contexts.identity.application.context import IdentityDeps, Tx
from dollarguru.contexts.identity.application.ports import (
    ConsentView,
    HouseholdView,
    MembershipView,
    PersonView,
    UserView,
)
from dollarguru.contexts.identity.domain.errors import (
    ConsentRevokedError,
    InvalidInputError,
    NotFoundError,
    PermissionDeniedError,
)
from dollarguru.contexts.identity.domain.household import (
    ActiveConsent,
    ConsentKind,
    Relationship,
    check_birth_date,
    check_can_create_household,
    check_can_grant,
    clean_name,
)
from dollarguru.contexts.identity.domain.roles import Permission, Role, require

# Fixed at creation in M0.4: changing either later would re-interpret stored amounts and rules.
SUPPORTED_CURRENCIES = frozenset({"CAD"})
SUPPORTED_JURISDICTIONS = frozenset(
    {"CA-AB", "CA-BC", "CA-MB", "CA-NB", "CA-NL", "CA-NS", "CA-NT", "CA-NU", "CA-ON", "CA-PE",
     "CA-QC", "CA-SK", "CA-YT"}
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class Me:
    user: UserView
    memberships: list[MembershipView]
    current_household_id: UUID | None

    @property
    def next_step(self) -> str | None:
        if not self.memberships:
            return "create_or_join_household"
        if self.current_household_id is None:
            return "select_household"
        return None


@dataclass(frozen=True, slots=True)
class Actor:
    """The caller inside a household: who they are and their role there."""

    user_id: UUID
    household_id: UUID
    role: Role | None


async def me(tx: Tx, *, user_id: UUID, current_household_id: UUID | None) -> Me:
    return Me(await tx.repo.user(user_id), await tx.repo.memberships(user_id), current_household_id)


@dataclass(frozen=True, slots=True)
class NewHousehold:
    household_id: UUID
    name: str
    base_currency: str
    home_jurisdiction: str
    my_display_name: str | None
    my_birth_date: date | None


async def create_household(
    deps: IdentityDeps, tx: Tx, request: NewHousehold, *, user_id: UUID, session_id: UUID | None
) -> HouseholdView:
    """Create a household with the caller as owner. `tx` is scoped to `request.household_id`."""
    household_id = request.household_id
    memberships = await tx.repo.memberships(user_id)
    owned = sum(1 for m in memberships if m.role is Role.OWNER)
    check_can_create_household(deps.config.signup, owned, deps.config.max_owned_households)
    if request.base_currency not in SUPPORTED_CURRENCIES:
        raise InvalidInputError(f"base_currency must be one of {sorted(SUPPORTED_CURRENCIES)}")
    if request.home_jurisdiction not in SUPPORTED_JURISDICTIONS:
        raise InvalidInputError("home_jurisdiction must be a Canadian province or territory code")
    now = deps.clock.now()
    user = await tx.repo.user(user_id)
    display = request.my_display_name or user.display_name
    if display is None:
        raise InvalidInputError("me.display_name is required (Apple did not share a name)")
    await tx.repo.create_household(
        id=household_id,
        name=clean_name(request.name, "name"),
        base_currency=request.base_currency,
        home_jurisdiction=request.home_jurisdiction,
        now=now,
    )
    await tx.repo.add_membership(
        user_id=user_id, household_id=household_id, role=Role.OWNER, now=now
    )
    person_id = deps.ids.new()
    await tx.repo.add_person(
        id=person_id,
        household_id=household_id,
        display_name=clean_name(display, "display_name"),
        birth_date=check_birth_date(request.my_birth_date, deps.clock.today()),
        relationship=Relationship.SELF,
        is_tax_filer=True,
        user_id=user_id,
    )
    if session_id is not None:
        await tx.repo.select_household(session_id, household_id)
    await tx.record.audit(
        actor=f"user:{user_id}",
        action="household.created",
        target_kind="household",
        target_id=str(household_id),
        meta={"owner_person_id": str(person_id)},
    )
    await tx.record.event(
        aggregate="household",
        aggregate_id=household_id,
        type="HouseholdCreated",
        payload={"household_id": str(household_id), "owner_user_id": str(user_id)},
    )
    return await tx.repo.household()


async def household(tx: Tx, actor: Actor) -> HouseholdView:
    require(actor.role, Permission.HOUSEHOLD_READ)
    return await tx.repo.household()


async def rename_household(tx: Tx, actor: Actor, name: str) -> HouseholdView:
    require(actor.role, Permission.HOUSEHOLD_MANAGE)
    await tx.repo.rename_household(clean_name(name, "name"))
    await tx.record.audit(
        actor=f"user:{actor.user_id}",
        action="household.renamed",
        target_kind="household",
        target_id=str(actor.household_id),
    )
    return await tx.repo.household()


# ───────────── persons


async def persons(tx: Tx, actor: Actor) -> list[PersonView]:
    require(actor.role, Permission.HOUSEHOLD_READ)
    return await tx.repo.persons()


async def add_person(
    deps: IdentityDeps,
    tx: Tx,
    actor: Actor,
    *,
    display_name: str,
    birth_date: date | None,
    relationship: Relationship,
    is_tax_filer: bool,
) -> PersonView:
    require(actor.role, Permission.PERSONS_MANAGE)
    if relationship is Relationship.SELF:
        raise InvalidInputError("a household's 'self' person is created with the household")
    person_id = deps.ids.new()
    await tx.repo.add_person(
        id=person_id,
        household_id=actor.household_id,
        display_name=clean_name(display_name, "display_name"),
        birth_date=check_birth_date(birth_date, deps.clock.today()),
        relationship=relationship,
        is_tax_filer=is_tax_filer,
        user_id=None,
    )
    await tx.record.audit(
        actor=f"user:{actor.user_id}",
        action="person.created",
        target_kind="person",
        target_id=str(person_id),
        meta={"relationship": relationship.value},
    )
    return await _person_or_fail(tx, person_id)


async def update_person(
    deps: IdentityDeps,
    tx: Tx,
    actor: Actor,
    person_id: UUID,
    *,
    display_name: str | None,
    birth_date: date | None,
    clear_birth_date: bool,
    is_tax_filer: bool | None,
) -> PersonView:
    current = await tx.repo.person(person_id)
    if current is None:
        raise NotFoundError("no such person")
    if current.user_id != actor.user_id:
        require(actor.role, Permission.PERSONS_MANAGE)
    new_birth = None if clear_birth_date else (birth_date or current.birth_date)
    await tx.repo.update_person(
        person_id,
        display_name=clean_name(display_name, "display_name")
        if display_name
        else current.display_name,
        birth_date=check_birth_date(new_birth, deps.clock.today()),
        is_tax_filer=current.is_tax_filer if is_tax_filer is None else is_tax_filer,
    )
    await tx.record.audit(
        actor=f"user:{actor.user_id}",
        action="person.updated",
        target_kind="person",
        target_id=str(person_id),
    )
    return await _person_or_fail(tx, person_id)


# ───────────── consents


async def consents(tx: Tx, actor: Actor) -> list[ConsentView]:
    require(actor.role, Permission.HOUSEHOLD_READ)
    return await tx.repo.consents()


async def _may_manage_consent_for(tx: Tx, actor: Actor, person_id: UUID | None) -> None:
    if person_id is not None:
        person = await tx.repo.person(person_id)
        if person is None:
            raise NotFoundError("no such person")
        if person.user_id == actor.user_id:
            return  # everyone controls their own consents (NFR-013)
    require(actor.role, Permission.CONSENTS_MANAGE_ANY)


async def _only_for_oneself(tx: Tx, actor: Actor, person_id: UUID | None) -> None:
    """Sending text about someone's spending to Claude is theirs alone to agree to, so not even
    an owner can agree for another person. Anyone who manages consents can withdraw it."""
    person = await tx.repo.person(person_id) if person_id is not None else None
    if person is None or person.user_id != actor.user_id:
        raise PermissionDeniedError("each person agrees to this for themselves")


async def grant_consent(
    deps: IdentityDeps, tx: Tx, actor: Actor, *, person_id: UUID | None, kind: ConsentKind
) -> ConsentView:
    await _may_manage_consent_for(tx, actor, person_id)
    if kind is ConsentKind.LLM_CATEGORIZATION:
        await _only_for_oneself(tx, actor, person_id)
    active = [
        ActiveConsent(str(c.person_id) if c.person_id else None, c.kind)
        for c in await tx.repo.consents()
        if c.revoked_at is None
    ]
    check_can_grant(kind, str(person_id) if person_id else None, active)
    consent_id = deps.ids.new()
    await tx.repo.add_consent(
        id=consent_id,
        household_id=actor.household_id,
        person_id=person_id,
        kind=kind,
        now=deps.clock.now(),
    )
    await tx.record.audit(
        actor=f"user:{actor.user_id}",
        action="consent.granted",
        target_kind="consent",
        target_id=str(consent_id),
        meta={"kind": kind.value},
    )
    await tx.record.event(
        aggregate="consent",
        aggregate_id=consent_id,
        type="ConsentGranted",
        payload={"consent_id": str(consent_id), "kind": kind.value,
                 "person_id": str(person_id) if person_id else None},
    )  # fmt: skip
    return await _consent_or_fail(tx, consent_id)


async def revoke_consent(deps: IdentityDeps, tx: Tx, actor: Actor, consent_id: UUID) -> ConsentView:
    current = await tx.repo.consent(consent_id)
    if current is None:
        raise NotFoundError("no such consent")
    await _may_manage_consent_for(tx, actor, current.person_id)
    if current.revoked_at is not None or not await tx.repo.revoke_consent(
        consent_id, deps.clock.now()
    ):
        raise ConsentRevokedError("consent is already revoked")
    await tx.record.audit(
        actor=f"user:{actor.user_id}",
        action="consent.revoked",
        target_kind="consent",
        target_id=str(consent_id),
        meta={"kind": current.kind.value},
    )
    await tx.record.event(
        aggregate="consent",
        aggregate_id=consent_id,
        type="ConsentRevoked",
        payload={"consent_id": str(consent_id), "kind": current.kind.value,
                 "person_id": str(current.person_id) if current.person_id else None},
    )  # fmt: skip
    return await _consent_or_fail(tx, consent_id)


async def _person_or_fail(tx: Tx, person_id: UUID) -> PersonView:
    found = await tx.repo.person(person_id)
    if found is None:
        raise NotFoundError("no such person")
    return found


async def _consent_or_fail(tx: Tx, consent_id: UUID) -> ConsentView:
    found = await tx.repo.consent(consent_id)
    if found is None:
        raise NotFoundError("no such consent")
    return found


@dataclass(frozen=True, slots=True)
class ClaudeConsent:
    """One person with a sign-in, and since when they agree to category questions to Claude."""

    person_id: UUID
    display_name: str
    agreed_at: datetime | None
    is_caller: bool


async def claude_consents(tx: Tx, actor: Actor) -> list[ClaudeConsent]:
    require(actor.role, Permission.HOUSEHOLD_READ)
    since = {
        c.person_id: c.granted_at
        for c in await tx.repo.consents()
        if c.kind is ConsentKind.LLM_CATEGORIZATION and c.revoked_at is None
    }
    return [
        ClaudeConsent(p.id, p.display_name, since.get(p.id), p.user_id == actor.user_id)
        for p in await tx.repo.persons()
        if p.user_id is not None and p.left_at is None
    ]


async def set_claude_consent(
    deps: IdentityDeps, tx: Tx, actor: Actor, *, agreed: bool
) -> list[ClaudeConsent]:
    """Agree or withdraw for oneself. Asking for what is already so changes nothing."""
    me = next((p for p in await claude_consents(tx, actor) if p.is_caller), None)
    if me is None:
        raise NotFoundError("you are not listed as a person in this household")
    kind = ConsentKind.LLM_CATEGORIZATION
    if agreed and me.agreed_at is None:
        await grant_consent(deps, tx, actor, person_id=me.person_id, kind=kind)
    elif not agreed:
        for c in await tx.repo.consents():
            if c.kind is kind and c.person_id == me.person_id and c.revoked_at is None:
                await revoke_consent(deps, tx, actor, c.id)
    return await claude_consents(tx, actor)
