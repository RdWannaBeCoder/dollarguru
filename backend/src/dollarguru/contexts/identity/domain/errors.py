"""Identity errors. Each carries a stable `code` the API returns, and an HTTP status.

Messages never contain tokens, Apple JWTs, challenges or key material (CLAUDE.md #7), and sign-in
failures never say whether a user exists.
"""

from __future__ import annotations

from typing import ClassVar

from dollarguru.core.errors import DomainError


class IdentityError(DomainError):
    code: ClassVar[str] = "identity_error"
    status: ClassVar[int] = 400


class AuthenticationError(IdentityError):
    """Generic sign-in or token failure. The message is for logs, never for the client."""

    code = "authentication_failed"
    status = 401


class InvalidCredentialsError(AuthenticationError):
    """A token, signature or challenge did not verify."""


class SignCountRegressedError(InvalidCredentialsError):
    """A passkey's counter went backwards: a cloned credential is likely."""


class TokenExpiredError(AuthenticationError):
    code = "token_expired"


class RefreshReusedError(AuthenticationError):
    """A spent refresh token was presented: the whole family is revoked."""

    code = "refresh_reused"


class DeviceAttestationError(AuthenticationError):
    code = "device_attestation_failed"


class PermissionDeniedError(IdentityError):
    code = "forbidden"
    status = 403


class SignupPausedError(PermissionDeniedError):
    code = "signup_paused"


class HouseholdLimitError(PermissionDeniedError):
    code = "household_limit_reached"


class StepUpRequiredError(PermissionDeniedError):
    code = "step_up_required"


class NotFoundError(IdentityError):
    code = "not_found"
    status = 404


class ConflictError(IdentityError):
    code = "conflict"
    status = 409


class HouseholdRequiredError(ConflictError):
    code = "household_required"


class LastOwnerError(ConflictError):
    code = "last_owner"


class OtherSignInError(ConflictError):
    code = "other_sign_in"


class HouseholdNotEmptyError(ConflictError):
    code = "household_not_empty"


class InvitesOffError(PermissionDeniedError):
    code = "invites_off"


class InvitationNotValidError(NotFoundError):
    """Wrong, used, expired or cancelled: the answer never says which."""

    code = "invitation_not_valid"


class ConsentActiveError(ConflictError):
    code = "consent_already_active"


class ConsentRevokedError(ConflictError):
    code = "consent_already_revoked"


class InvalidInputError(IdentityError):
    code = "invalid_input"
    status = 422


class RateLimitedError(IdentityError):
    code = "rate_limited"
    status = 429
