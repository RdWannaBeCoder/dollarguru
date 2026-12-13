"""Sign in with Apple from the iPhone app, refresh, sign-out, devices and `GET /me`."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from dollarguru.contexts.identity.application import households, sessions, sign_in
from dollarguru.db.web import Principal, current_principal
from dollarguru.entrypoints.http.deps import (
    LIMIT_CHALLENGE,
    LIMIT_REFRESH,
    LIMIT_SIGN_IN,
    Identity,
    UserTx,
    limit,
)
from dollarguru.entrypoints.http.schemas import (
    AppleSignInRequest,
    ChallengeRequest,
    ChallengeResponse,
    DeviceOut,
    MeOut,
    Problem,
    RefreshRequest,
    SelectHouseholdRequest,
    TokenResponse,
)
from dollarguru.entrypoints.http.wiring import to_resolved

AUTH_ERRORS: dict[int | str, dict[str, object]] = {
    401: {"model": Problem, "description": "Sign-in failed or the token is not valid"},
    429: {"model": Problem, "description": "Too many attempts"},
    503: {"model": Problem, "description": "Sign-in is not configured"},
}

router = APIRouter(prefix="/v1", tags=["auth"])
CurrentPrincipal = Annotated[Principal, Depends(current_principal)]


@router.post("/auth/challenge", operation_id="createAuthChallenge", responses=AUTH_ERRORS)
async def create_challenge(
    body: ChallengeRequest, request: Request, deps: Identity
) -> ChallengeResponse:
    """A single-use challenge for Sign in with Apple and App Attest (valid 5 minutes)."""
    limit(request, deps, "challenge", LIMIT_CHALLENGE)
    issued = await sign_in.issue_challenge(deps, body.purpose)
    return ChallengeResponse(challenge=issued.challenge, expires_at=issued.expires_at)


@router.post("/auth/apple/sign-in", operation_id="signInWithApple", responses=AUTH_ERRORS)
async def sign_in_with_apple(
    body: AppleSignInRequest, request: Request, deps: Identity
) -> TokenResponse:
    """Verify Apple's identity token and the App Attest key, and issue a token pair."""
    limit(request, deps, "sign_in", LIMIT_SIGN_IN)
    result = await sign_in.sign_in_app(
        deps,
        identity_token=body.identity_token,
        challenge=body.challenge,
        device=sign_in.DeviceRegistration(
            key_id=body.device.key_id,
            attestation=body.device.attestation,
            public_key=body.device.public_key,
            name=body.device.name,
            platform=body.device.platform,
        ),
        given_name=body.given_name,
        family_name=body.family_name,
    )
    async with deps.scopes.user(result.user_id) as tx:
        me = await households.me(
            tx, user_id=result.user_id, current_household_id=await sessions.default_household(
                tx, result.user_id
            )
        )  # fmt: skip
    t = result.tokens
    return TokenResponse(
        access_token=t.access_token,
        access_expires_at=t.access_expires_at,
        refresh_token=t.refresh_token,
        refresh_expires_at=t.refresh_expires_at,
        device_id=result.device_id,
        me=MeOut.of(me),
    )


@router.post("/auth/refresh", operation_id="refreshSession", responses=AUTH_ERRORS)
async def refresh(body: RefreshRequest, request: Request, deps: Identity) -> TokenResponse:
    """Rotate the token pair. The device proves possession with an App Attest assertion."""
    limit(request, deps, "refresh", LIMIT_REFRESH)
    t = await sessions.refresh(
        deps,
        refresh_token=body.refresh_token,
        device_id=body.device_id,
        timestamp=body.timestamp,
        proof=body.assertion,
    )
    return TokenResponse(
        access_token=t.access_token,
        access_expires_at=t.access_expires_at,
        refresh_token=t.refresh_token,
        refresh_expires_at=t.refresh_expires_at,
        device_id=body.device_id,
    )


@router.post(
    "/auth/sign-out",
    operation_id="signOut",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=AUTH_ERRORS,
)
async def sign_out(principal: CurrentPrincipal, deps: Identity) -> Response:
    """Sign out this device (app) or this browser session (console)."""
    await sessions.sign_out(
        deps, user_id=principal.user_id, session=to_resolved(principal, deps.clock.now())
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me", operation_id="getMe", tags=["households"], responses=AUTH_ERRORS)
async def get_me(principal: CurrentPrincipal, tx: UserTx) -> MeOut:
    """The signed-in user, their households and what to do next."""
    me = await households.me(
        tx, user_id=principal.user_id, current_household_id=principal.household_id
    )
    return MeOut.of(me)


@router.post(
    "/session/household",
    operation_id="selectHousehold",
    tags=["households"],
    responses={**AUTH_ERRORS, 404: {"model": Problem}},
)
async def select_household(
    body: SelectHouseholdRequest, principal: CurrentPrincipal, tx: UserTx
) -> MeOut:
    """Act in another household the user belongs to (this session only)."""
    if principal.session_id is None:  # pragma: no cover - resolved principals carry one
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, {"code": "authentication_failed"})
    await sessions.select_household(
        tx, user_id=principal.user_id, session_id=principal.session_id,
        household_id=body.household_id,
    )  # fmt: skip
    return MeOut.of(
        await households.me(tx, user_id=principal.user_id, current_household_id=body.household_id)
    )


@router.get("/devices", operation_id="listDevices", responses=AUTH_ERRORS)
async def list_devices(tx: UserTx, _: CurrentPrincipal) -> list[DeviceOut]:
    """The user's signed-in phones, including revoked ones."""
    return [DeviceOut.of(d) for d in await sessions.list_devices(tx)]


@router.delete(
    "/devices/{device_id}",
    operation_id="revokeDevice",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={**AUTH_ERRORS, 404: {"model": Problem}},
)
async def revoke_device(
    device_id: UUID, principal: CurrentPrincipal, tx: UserTx, deps: Identity
) -> Response:
    """Sign a lost or old phone out everywhere, effective on its next request."""
    await sessions.revoke_device(deps, tx, user_id=principal.user_id, device_id=device_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
