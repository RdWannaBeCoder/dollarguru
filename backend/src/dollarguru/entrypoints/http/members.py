"""Members, invitations and joining (docs/specs/M1.12.md §4, §6).

A session in the web console must have confirmed with a passkey, or signed in, in the last few
minutes before it changes who belongs to the household; the app asks for Face ID itself.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.identity.application import members as svc
from dollarguru.contexts.identity.application.context import IdentityDeps
from dollarguru.contexts.identity.application.ports import MemberRow
from dollarguru.contexts.identity.domain.errors import StepUpRequiredError
from dollarguru.contexts.identity.domain.household import Relationship
from dollarguru.contexts.identity.domain.roles import Role
from dollarguru.db.web import Principal, current_principal, household_session
from dollarguru.entrypoints.http.deps import (
    HouseholdActor,
    HouseholdTx,
    Identity,
    UserTx,
    limit,
)
from dollarguru.entrypoints.http.households import ERRORS
from dollarguru.entrypoints.http.idempotent import IdempotencyKey, respond_once
from dollarguru.entrypoints.http.wiring import make_tx

router = APIRouter(prefix="/v1", tags=["members"])

type Caller = Annotated[Principal, Depends(current_principal)]
type Session = Annotated[AsyncSession, Depends(household_session)]
type MemberRole = Literal["owner", "adult", "viewer"]
type NewRelationship = Literal["partner", "child", "other"]
JOIN_PER_ADDRESS = 30


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MemberOut(BaseModel):
    user_id: UUID
    person_id: UUID | None
    display_name: str
    role: Literal["owner", "adult", "viewer", "advisor"]
    joined_at: datetime
    is_you: bool

    @classmethod
    def of(cls, m: MemberRow, me: UUID) -> MemberOut:
        return cls(
            user_id=m.user_id,
            person_id=m.person_id,
            display_name=m.display_name,
            role=m.role.value,
            joined_at=m.joined_at,
            is_you=m.user_id == me,
        )


class LeftMemberOut(BaseModel):
    person_id: UUID
    display_name: str
    left_at: datetime


class MemberList(BaseModel):
    members: list[MemberOut]
    left: list[LeftMemberOut] = Field(
        description="Who left. Their own accounts that weren't shared stay sealed"
    )

    @classmethod
    def of(cls, found: svc.Members, me: UUID) -> MemberList:
        return cls(
            members=[MemberOut.of(m, me) for m in found.members],
            left=[
                LeftMemberOut(person_id=p.person_id, display_name=p.display_name, left_at=p.left_at)
                for p in found.left
            ],
        )


class MemberPatch(_In):
    role: MemberRole


class InvitationIn(_In):
    role: MemberRole
    person_id: UUID | None = Field(default=None, description="Someone already listed")
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    relationship: NewRelationship | None = None


class InvitationOut(BaseModel):
    id: UUID
    display_name: str
    role: MemberRole
    status: Literal["sent", "waiting", "confirmed", "declined", "cancelled", "expired"]
    created_at: datetime
    expires_at: datetime
    match_number: str | None = Field(
        description="While waiting: compare it with the number on their screen, then confirm"
    )

    @classmethod
    def of(cls, found: svc.Invitation) -> InvitationOut:
        return cls(**_shown(found))


class NewInvitationOut(InvitationOut):
    code: str = Field(description="Shown this once. Works for one person, until it expires")


class InvitationList(BaseModel):
    enabled: bool = Field(description="Whether this server lets owners invite yet")
    invitations: list[InvitationOut]


class ConfirmIn(_In):
    match_number: str = Field(pattern=r"^[0-9]{6}$")


class JoinIn(_In):
    code: str = Field(min_length=1, max_length=64)


class JoinRequestOut(BaseModel):
    id: UUID
    household_name: str
    invited_by: str
    role: MemberRole
    status: Literal["waiting", "confirmed", "declined", "cancelled", "expired"]
    match_number: str | None = Field(description="Read it to the person who invited you")
    household_id: UUID | None = Field(description="Once confirmed: select it to go on")

    @classmethod
    def of(cls, found: svc.Invitation) -> JoinRequestOut:
        confirmed = found.status.value == "confirmed"
        shown = _shown(found)
        return cls(
            id=found.row.id,
            household_name=found.row.household_name,
            invited_by=found.row.invited_by_name,
            role=shown["role"],
            status=shown["status"],
            match_number=shown["match_number"],
            household_id=found.row.household_id if confirmed else None,
        )


class JoinRequestList(BaseModel):
    requests: list[JoinRequestOut]


def _shown(found: svc.Invitation) -> dict[str, Any]:
    row = found.row
    return {
        "id": row.id,
        "display_name": row.display_name,
        "role": row.role.value,
        "status": found.status.value,
        "created_at": row.created_at,
        "expires_at": row.expires_at,
        "match_number": row.match_number if found.status.value == "waiting" else None,
    }


def check_recent(deps: IdentityDeps, principal: Principal) -> None:
    """A console left open must not be enough to change who belongs to the household."""
    if principal.kind != "console":
        return
    at = principal.step_up_at
    if at is None or deps.clock.now() - at > deps.config.policy.step_up_ttl:
        raise StepUpRequiredError("confirm with your passkey again")


def recent(deps: Identity, principal: Caller) -> None:
    check_recent(deps, principal)


RECENT = [Depends(recent)]


# ───────────── members


@router.get("/members", operation_id="listMembers", responses=ERRORS)
async def list_members(tx: HouseholdTx, actor: HouseholdActor) -> MemberList:
    """Everyone who signs in to the household, and who left. People without a sign-in are in
    `/v1/persons`."""
    return MemberList.of(await svc.members(tx, actor), actor.user_id)


@router.patch(
    "/members/{user_id}",
    operation_id="changeMemberRole",
    response_model=MemberList,
    responses=ERRORS,
    dependencies=RECENT,
)
async def change_role(
    user_id: UUID,
    body: MemberPatch,
    request: Request,
    session: Session,
    principal: Caller,
    actor: HouseholdActor,
    deps: Identity,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Change what a member may do (owner). A household keeps at least one owner."""

    async def handler() -> MemberList:
        found = await svc.change_role(make_tx(session), actor, user_id, Role(body.role))
        return MemberList.of(found, actor.user_id)

    return await respond_once(
        session, request, principal, idempotency_key, body, 200, handler, deps.clock.now()
    )


@router.delete(
    "/members/{user_id}",
    operation_id="removeMember",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=RECENT,
)
async def remove_member(
    user_id: UUID, tx: HouseholdTx, actor: HouseholdActor, deps: Identity
) -> Response:
    """Leave the household, or remove someone (owner). Access ends at once and their bank
    logins are disconnected. Shared accounts stay; their other accounts are sealed until the
    same Apple sign-in comes back."""
    await svc.remove(deps, tx, actor, user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/household",
    operation_id="deleteHousehold",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    dependencies=RECENT,
)
async def delete_household(tx: HouseholdTx, actor: HouseholdActor) -> Response:
    """Delete a household without accounts, files or other members (owner)."""
    await svc.delete_household(tx, actor)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ───────────── inviting


@router.get("/invitations", operation_id="listInvitations", responses=ERRORS)
async def list_invitations(
    tx: HouseholdTx, actor: HouseholdActor, deps: Identity
) -> InvitationList:
    """Invitations and who is waiting to be confirmed (owner), newest first."""
    found = await svc.invitations(deps, tx, actor)
    return InvitationList(
        enabled=deps.config.invites, invitations=[InvitationOut.of(i) for i in found]
    )


@router.post(
    "/invitations",
    operation_id="createInvitation",
    status_code=status.HTTP_201_CREATED,
    responses=ERRORS,
    dependencies=RECENT,
)
async def create_invitation(
    body: InvitationIn, tx: HouseholdTx, actor: HouseholdActor, deps: Identity
) -> NewInvitationOut:
    """Invite someone (owner). The answer holds the code, once: it is not stored, so this takes
    no `Idempotency-Key`. Cancel the first one if you retried."""
    made, code = await svc.invite(
        deps,
        tx,
        actor,
        svc.InviteRequest(
            role=Role(body.role),
            person_id=body.person_id,
            display_name=body.display_name,
            relationship=Relationship(body.relationship) if body.relationship else None,
        ),
    )
    return NewInvitationOut(**_shown(made), code=code)


@router.delete(
    "/invitations/{invitation_id}",
    operation_id="cancelInvitation",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
)
async def cancel_invitation(
    invitation_id: UUID, tx: HouseholdTx, actor: HouseholdActor, deps: Identity
) -> Response:
    """Cancel an invitation (owner). Its code stops working."""
    await svc.cancel(deps, tx, actor, invitation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/invitations/{invitation_id}/confirm",
    operation_id="confirmInvitation",
    response_model=InvitationOut,
    responses=ERRORS,
    dependencies=RECENT,
)
async def confirm_invitation(
    invitation_id: UUID,
    body: ConfirmIn,
    request: Request,
    session: Session,
    principal: Caller,
    actor: HouseholdActor,
    deps: Identity,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Let in the person who entered the code (owner), after comparing the numbers."""

    async def handler() -> InvitationOut:
        return InvitationOut.of(
            await svc.confirm(
                deps, make_tx(session), actor, invitation_id, match_number=body.match_number
            )
        )

    return await respond_once(
        session, request, principal, idempotency_key, body, 200, handler, deps.clock.now()
    )


@router.post(
    "/invitations/{invitation_id}/decline", operation_id="declineInvitation", responses=ERRORS
)
async def decline_invitation(
    invitation_id: UUID, tx: HouseholdTx, actor: HouseholdActor, deps: Identity
) -> InvitationOut:
    """Turn away the person who entered the code (owner)."""
    return InvitationOut.of(await svc.decline(deps, tx, actor, invitation_id))


# ───────────── joining


@router.post("/join", operation_id="joinHousehold", responses=ERRORS)
async def join(body: JoinIn, request: Request, principal: Caller, deps: Identity) -> JoinRequestOut:
    """Enter an invitation code. You see nothing of the household until its owner confirms.
    Wrong, used, expired and cancelled codes get the same answer."""
    limit(request, deps, "join", JOIN_PER_ADDRESS)
    return JoinRequestOut.of(await svc.join(deps, user_id=principal.user_id, code=body.code))


@router.get("/join", operation_id="listJoinRequests", responses=ERRORS)
async def my_requests(tx: UserTx, principal: Caller, deps: Identity) -> JoinRequestList:
    """What became of the codes you entered, newest first."""
    found = await svc.my_requests(deps, tx, principal.user_id)
    return JoinRequestList(requests=[JoinRequestOut.of(i) for i in found])
