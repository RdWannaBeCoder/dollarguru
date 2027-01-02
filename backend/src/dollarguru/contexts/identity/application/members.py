"""Who belongs to a household: inviting, joining, roles and leaving (docs/specs/M1.12.md §4).

Joining takes three steps, so that a forwarded or stolen code lets nobody in: an owner makes a
code, someone signs in and enters it, and an owner confirms the number both of them see.
Whoever leaves loses access at once. Their place stays theirs, and so do their own accounts
that weren't shared: the database hides those until the same sign-in is a member again.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from dollarguru.contexts.identity.application.context import IdentityDeps, Tx
from dollarguru.contexts.identity.application.households import Actor
from dollarguru.contexts.identity.application.ports import (
    InvitationRow,
    LeftRow,
    MemberRow,
    NewInvitation,
)
from dollarguru.contexts.identity.domain.errors import (
    ConflictError,
    HouseholdNotEmptyError,
    InvalidInputError,
    InvitationNotValidError,
    InvitesOffError,
    LastOwnerError,
    NotFoundError,
    OtherSignInError,
)
from dollarguru.contexts.identity.domain.household import Relationship, clean_name
from dollarguru.contexts.identity.domain.invitations import (
    CODE_BYTES,
    LIFETIME,
    MAX_OPEN,
    NUMBER_BYTES,
    TIME_TO_CONFIRM,
    InvitationStatus,
    code_hash,
    make_code,
    make_match_number,
    status_of,
)
from dollarguru.contexts.identity.domain.roles import Permission, Role, require

INVITABLE = frozenset({Role.OWNER, Role.ADULT, Role.VIEWER})
JOINS_PER_MINUTE = 10


@dataclass(frozen=True, slots=True)
class Members:
    members: list[MemberRow]
    left: list[LeftRow]


@dataclass(frozen=True, slots=True)
class Invitation:
    row: InvitationRow
    status: InvitationStatus


async def _audit(tx: Tx, actor: UUID, action: str, kind: str, target: UUID, **meta: str) -> None:
    await tx.record.audit(
        actor=f"user:{actor}", action=action, target_kind=kind, target_id=str(target), meta=meta
    )


# ───────────── members


async def members(tx: Tx, actor: Actor) -> Members:
    require(actor.role, Permission.HOUSEHOLD_READ)
    return Members(await tx.repo.members(), await tx.repo.left())


async def _keeping_an_owner(tx: Tx, user_id: UUID) -> Role:
    """This member's role, if the household has an owner without them. The roles are locked, so
    two owners can't both leave at once."""
    roles = await tx.repo.lock_members()
    if user_id not in roles:
        raise NotFoundError("no such member")
    if roles[user_id] is Role.OWNER and list(roles.values()).count(Role.OWNER) == 1:
        raise LastOwnerError("a household keeps at least one owner; make someone else owner first")
    return roles[user_id]


async def change_role(tx: Tx, actor: Actor, user_id: UUID, role: Role) -> Members:
    require(actor.role, Permission.MEMBERS_MANAGE)
    if role not in INVITABLE:
        raise InvalidInputError("a role is owner, adult or viewer")
    if (await tx.repo.lock_members()).get(user_id) is not role:
        old = await _keeping_an_owner(tx, user_id)
        await tx.repo.set_role(user_id, role)
        await _audit(tx, actor.user_id, "member.role_changed", "membership", user_id,
                     before=old.value, after=role.value)  # fmt: skip
    return Members(await tx.repo.members(), await tx.repo.left())


async def remove(deps: IdentityDeps, tx: Tx, actor: Actor, user_id: UUID) -> None:
    """Leave, or be removed by an owner. Their bank logins are disconnected by whoever listens
    to `MemberLeft`."""
    if user_id != actor.user_id:
        require(actor.role, Permission.MEMBERS_MANAGE)
    await _keeping_an_owner(tx, user_id)
    place = await tx.repo.place_of(user_id)
    for c in await tx.repo.end_membership(user_id, deps.clock.now()):
        await tx.record.event(
            aggregate="consent",
            aggregate_id=c.id,
            type="ConsentRevoked",
            payload={"consent_id": str(c.id), "kind": c.kind, "person_id": str(c.person_id)},
        )
    action = "member.left" if user_id == actor.user_id else "member.removed"
    await _audit(tx, actor.user_id, action, "membership", user_id)
    await tx.record.event(
        aggregate="household",
        aggregate_id=actor.household_id,
        type="MemberLeft",
        payload={"user_id": str(user_id), "person_id": str(place) if place else None},
    )


async def delete_household(tx: Tx, actor: Actor) -> None:
    """Only one that was made by mistake: nobody else in it, no accounts, no files (M1.16 does
    the rest). Its own history goes with it, apart from the audit log."""
    require(actor.role, Permission.HOUSEHOLD_MANAGE)
    if not await tx.repo.household_empty():
        raise HouseholdNotEmptyError(
            "only a household without accounts, files or other members can be deleted"
        )
    await _audit(tx, actor.user_id, "household.deleted", "household", actor.household_id)
    await tx.repo.delete_household()


# ───────────── inviting (owners)


@dataclass(frozen=True, slots=True)
class InviteRequest:
    role: Role
    person_id: UUID | None  # someone already listed, or a name and relationship
    display_name: str | None
    relationship: Relationship | None


def _view(deps: IdentityDeps, row: InvitationRow) -> Invitation:
    status = status_of(
        outcome=row.outcome,
        claimed=row.claimed_by is not None,
        expires_at=row.expires_at,
        now=deps.clock.now(),
    )
    return Invitation(row, status)


async def invitations(deps: IdentityDeps, tx: Tx, actor: Actor) -> list[Invitation]:
    require(actor.role, Permission.MEMBERS_MANAGE)
    return [_view(deps, r) for r in await tx.repo.invitations()]


async def invite(
    deps: IdentityDeps, tx: Tx, actor: Actor, request: InviteRequest
) -> tuple[Invitation, str]:
    """A new invitation and its code, which is never shown again."""
    require(actor.role, Permission.MEMBERS_MANAGE)
    if not deps.config.invites:
        raise InvitesOffError("inviting is not switched on for this server yet")
    if request.role not in INVITABLE:
        raise InvalidInputError("a role is owner, adult or viewer")
    roles = await tx.repo.lock_members()  # one invitation at a time, for the limit
    now = deps.clock.now()
    open_now = [
        i
        for i in await invitations(deps, tx, actor)
        if i.status in {InvitationStatus.SENT, InvitationStatus.WAITING}
    ]
    if len(open_now) >= MAX_OPEN:
        raise ConflictError("too many open invitations; cancel one first")
    name, relationship = request.display_name, request.relationship
    if request.person_id is not None:
        person = await tx.repo.person(request.person_id)
        if person is None:
            raise NotFoundError("no such person")
        if person.user_id in roles:
            raise ConflictError("this person already signs in to the household")
        name, relationship = person.display_name, person.relationship
        if relationship is Relationship.SELF:  # the one who made the household, now gone
            relationship = Relationship.OTHER
    if name is None or relationship is None:
        raise InvalidInputError("say who you invite: a listed person, or a name and relationship")
    if relationship is Relationship.SELF:
        raise InvalidInputError("relationship is partner, child or other")
    me = next((m for m in await tx.repo.members() if m.user_id == actor.user_id), None)
    household = await tx.repo.household()
    code = make_code(deps.random_bytes(CODE_BYTES))
    hashed = code_hash(code)
    if hashed is None:  # pragma: no cover - make_code always makes a code
        raise InvalidInputError("could not make a code")
    row = InvitationRow(
        id=deps.ids.new(),
        household_id=actor.household_id,
        household_name=household.name,
        role=request.role,
        person_id=request.person_id,
        display_name=clean_name(name, "display_name"),
        relationship=relationship,
        invited_by=actor.user_id,
        invited_by_name=me.display_name if me else household.name,
        created_at=now,
        expires_at=now + LIFETIME,
        claimed_by=None,
        claimed_at=None,
        match_number=None,
        outcome=None,
    )
    await tx.repo.add_invitation(NewInvitation(row, hashed))
    await _audit(tx, actor.user_id, "invitation.created", "household_invitation", row.id,
                 role=request.role.value)  # fmt: skip
    return _view(deps, row), code


async def _open(deps: IdentityDeps, tx: Tx, actor: Actor, invitation_id: UUID) -> Invitation:
    require(actor.role, Permission.MEMBERS_MANAGE)
    row = await tx.repo.invitation(invitation_id)
    if row is None:
        raise NotFoundError("no such invitation")
    found = _view(deps, row)
    if found.status not in {InvitationStatus.SENT, InvitationStatus.WAITING}:
        raise ConflictError(f"this invitation is {found.status.value}")
    return found


async def cancel(deps: IdentityDeps, tx: Tx, actor: Actor, invitation_id: UUID) -> None:
    found = await _open(deps, tx, actor, invitation_id)
    await tx.repo.close_invitation(
        found.row.id, outcome="cancelled", by=actor.user_id, now=deps.clock.now()
    )
    await _audit(tx, actor.user_id, "invitation.cancelled", "household_invitation", invitation_id)


async def decline(deps: IdentityDeps, tx: Tx, actor: Actor, invitation_id: UUID) -> Invitation:
    found = await _open(deps, tx, actor, invitation_id)
    if found.status is not InvitationStatus.WAITING:
        raise ConflictError("nobody has entered this code yet; cancel it instead")
    await tx.repo.close_invitation(
        found.row.id, outcome="declined", by=actor.user_id, now=deps.clock.now()
    )
    await _audit(tx, actor.user_id, "invitation.declined", "household_invitation", invitation_id)
    return await _read(deps, tx, invitation_id)


async def _read(deps: IdentityDeps, tx: Tx, invitation_id: UUID) -> Invitation:
    row = await tx.repo.invitation(invitation_id)
    if row is None:
        raise NotFoundError("no such invitation")
    return _view(deps, row)


async def confirm(
    deps: IdentityDeps, tx: Tx, actor: Actor, invitation_id: UUID, *, match_number: str
) -> Invitation:
    """Let in whoever entered the code. `match_number` is the one the owner compared, so a page
    that is out of date can't confirm anyone."""
    found = await _open(deps, tx, actor, invitation_id)
    row, now = found.row, deps.clock.now()
    if row.claimed_by is None or row.match_number != match_number:
        raise ConflictError("the numbers differ; don't let this person in")
    roles = await tx.repo.lock_members()
    if row.claimed_by in roles:
        raise ConflictError("this person is already a member")
    place = await _place(deps, tx, row)
    await tx.repo.add_membership(
        user_id=row.claimed_by, household_id=row.household_id, role=row.role, now=now
    )
    await tx.repo.take_place(place, row.claimed_by)
    await tx.repo.close_invitation(row.id, outcome="confirmed", by=actor.user_id, now=now)
    await _audit(tx, actor.user_id, "member.joined", "membership", row.claimed_by,
                 role=row.role.value)  # fmt: skip
    await tx.record.event(
        aggregate="household",
        aggregate_id=row.household_id,
        type="MemberJoined",
        payload={"user_id": str(row.claimed_by), "person_id": str(place)},
    )
    return await _read(deps, tx, invitation_id)


async def _place(deps: IdentityDeps, tx: Tx, row: InvitationRow) -> UUID:
    """The person they become: the one they were before, the one invited, or a new one."""
    if row.claimed_by is None:
        raise ConflictError("nobody has entered this code yet")
    before = await tx.repo.place_of(row.claimed_by)
    if before is not None:
        return before
    if row.person_id is not None:
        person = await tx.repo.person(row.person_id)
        if person is None or person.user_id is not None:
            raise ConflictError("someone else has this place now")
        return row.person_id
    person_id = deps.ids.new()
    await tx.repo.add_person(
        id=person_id,
        household_id=row.household_id,
        display_name=row.display_name,
        birth_date=None,
        relationship=row.relationship,
        is_tax_filer=row.relationship is not Relationship.CHILD,
        user_id=None,
    )
    return person_id


# ───────────── joining (anyone signed in)


async def join(deps: IdentityDeps, *, user_id: UUID, code: str) -> Invitation:
    """Enter a code. It only asks: an owner has to confirm before anything can be seen."""
    now = deps.clock.now()
    deps.limiter.hit(f"join:{user_id}", limit=JOINS_PER_MINUTE, now=now)
    hashed = code_hash(code)
    found = (
        await deps.lookup.invitation_by_code(hashed, user_id=user_id, now=now) if hashed else None
    )
    if found is None:
        raise InvitationNotValidError("this code is not valid; ask for a new one")
    async with deps.scopes.household(found.household_id, user_id) as tx:
        row = await tx.repo.invitation(found.invitation_id)  # locked: two people, one code
        if row is None or row.outcome is not None or row.claimed_by not in {None, user_id}:
            raise InvitationNotValidError("this code is not valid; ask for a new one")
        if row.claimed_by is None:
            await _may_claim(tx, row, user_id)
            await tx.repo.claim(
                row.id,
                user_id=user_id,
                match_number=make_match_number(deps.random_bytes(NUMBER_BYTES)),
                now=now,
                expires_at=max(row.expires_at, now + TIME_TO_CONFIRM),
            )
            await _audit(tx, user_id, "invitation.claimed", "household_invitation", row.id)
        return await _read(deps, tx, row.id)


async def _may_claim(tx: Tx, row: InvitationRow, user_id: UUID) -> None:
    if user_id in await tx.repo.lock_members():
        raise ConflictError("you already belong to this household")
    if row.person_id is None:
        return
    person, mine = await tx.repo.person(row.person_id), await tx.repo.place_of(user_id)
    if (person is not None and person.user_id not in {None, user_id}) or (
        mine is not None and mine != row.person_id
    ):
        raise OtherSignInError(
            "this place belongs to another Apple sign-in; use that one, or ask for a new invitation"
        )


async def my_requests(deps: IdentityDeps, tx: Tx, user_id: UUID) -> list[Invitation]:
    """What became of the codes this person entered, newest first."""
    return [_view(deps, r) for r in await tx.repo.my_requests(user_id)]
