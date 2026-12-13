"""WebAuthn passkeys through py_webauthn (user verification required, attestation `none`)."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from typing import Any
from uuid import UUID

import webauthn
from webauthn.helpers import parse_authenticator_data
from webauthn.helpers.exceptions import (
    InvalidAuthenticationResponse,
    InvalidRegistrationResponse,
    WebAuthnException,
)
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from dollarguru.contexts.identity.application.ports import VerifiedPasskey
from dollarguru.contexts.identity.domain.errors import (
    InvalidCredentialsError,
    SignCountRegressedError,
)

RP_NAME = "DollarGuru"


def _b64url(value: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except binascii.Error, ValueError:
        raise InvalidCredentialsError("not base64url") from None


def _response(credential: Mapping[str, object]) -> Mapping[str, Any]:
    response = credential.get("response")
    if not isinstance(response, Mapping):
        raise InvalidCredentialsError("credential has no response")
    return response  # pyright: ignore[reportUnknownVariableType]


class Passkeys:
    def __init__(self, *, rp_id: str, origin: str) -> None:
        self._rp_id = rp_id
        self._origin = origin

    def registration_options(
        self,
        *,
        challenge: bytes,
        user_id: UUID,
        user_name: str,
        display_name: str,
        exclude: list[bytes],
    ) -> dict[str, object]:
        options = webauthn.generate_registration_options(
            rp_id=self._rp_id,
            rp_name=RP_NAME,
            user_id=user_id.bytes,
            user_name=user_name,
            user_display_name=display_name,
            challenge=challenge,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
            exclude_credentials=[PublicKeyCredentialDescriptor(id=c) for c in exclude],
        )
        result: dict[str, object] = json.loads(webauthn.options_to_json(options))
        return result

    def verify_registration(
        self, credential: Mapping[str, object], *, challenge: bytes
    ) -> VerifiedPasskey:
        try:
            verified = webauthn.verify_registration_response(
                credential=dict(credential),
                expected_challenge=challenge,
                expected_rp_id=self._rp_id,
                expected_origin=self._origin,
                require_user_verification=True,
            )
        except (InvalidRegistrationResponse, WebAuthnException, ValueError, KeyError) as exc:
            raise InvalidCredentialsError(
                f"passkey registration rejected: {type(exc).__name__}"
            ) from None
        transports = _response(credential).get("transports")
        return VerifiedPasskey(
            credential_id=verified.credential_id,
            public_key=verified.credential_public_key,
            sign_count=verified.sign_count,
            aaguid=UUID(verified.aaguid) if verified.aaguid else None,
            backed_up=verified.credential_backed_up,
            transports=tuple(str(t) for t in transports) if isinstance(transports, list) else (),  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        )

    def authentication_options(self, *, challenge: bytes) -> dict[str, object]:
        options = webauthn.generate_authentication_options(
            rp_id=self._rp_id,
            challenge=challenge,
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        result: dict[str, object] = json.loads(webauthn.options_to_json(options))
        return result

    def verify_authentication(
        self,
        credential: Mapping[str, object],
        *,
        challenge: bytes,
        public_key: bytes,
        sign_count: int,
    ) -> int:
        try:
            verified = webauthn.verify_authentication_response(
                credential=dict(credential),
                expected_challenge=challenge,
                expected_rp_id=self._rp_id,
                expected_origin=self._origin,
                credential_public_key=public_key,
                credential_current_sign_count=sign_count,
                require_user_verification=True,
            )
        except (InvalidAuthenticationResponse, WebAuthnException, ValueError, KeyError) as exc:
            if self._regressed(credential, sign_count):
                raise SignCountRegressedError("passkey sign count went backwards") from None
            raise InvalidCredentialsError(
                f"passkey assertion rejected: {type(exc).__name__}"
            ) from None
        return verified.new_sign_count

    @staticmethod
    def _regressed(credential: Mapping[str, object], stored: int) -> bool:
        data = _response(credential).get("authenticatorData")
        if not isinstance(data, str):
            return False
        try:
            count = parse_authenticator_data(_b64url(data)).sign_count
        except WebAuthnException, InvalidCredentialsError, ValueError:
            return False
        return (count > 0 or stored > 0) and count <= stored

    def challenge_of(self, credential: Mapping[str, object]) -> bytes:
        raw = _response(credential).get("clientDataJSON")
        if not isinstance(raw, str):
            raise InvalidCredentialsError("credential has no clientDataJSON")
        try:
            client_data = json.loads(_b64url(raw))
        except ValueError:
            raise InvalidCredentialsError("clientDataJSON is not JSON") from None
        challenge = client_data.get("challenge") if isinstance(client_data, dict) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if not isinstance(challenge, str):
            raise InvalidCredentialsError("clientDataJSON has no challenge")
        return _b64url(challenge)

    def credential_id_of(self, credential: Mapping[str, object]) -> bytes:
        raw = credential.get("rawId") or credential.get("id")
        if not isinstance(raw, str):
            raise InvalidCredentialsError("credential has no id")
        return _b64url(raw)
