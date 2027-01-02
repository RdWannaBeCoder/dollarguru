"""Configuration and collaborators of the identity services, wired by the api entrypoint."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.identity.application.ports import (
    AppAttestVerifier,
    AppleTokenVerifier,
    AuthLookup,
    IdentityRepository,
    PasskeyVerifier,
    RateLimiter,
    Recorder,
)
from dollarguru.contexts.identity.domain.attest import app_id_hash
from dollarguru.contexts.identity.domain.household import SignupMode
from dollarguru.contexts.identity.domain.tokens import SessionPolicy
from dollarguru.core.clock import Clock
from dollarguru.core.ids import IdGenerator


class Environment(StrEnum):
    PROD = "prod"
    DEV = "dev"
    TEST = "test"


@dataclass(frozen=True, slots=True)
class IdentityConfig:
    """Deployment facts. Where it runs (a Mac, a VM, AWS) changes these values, not the code."""

    apple_team_id: str
    apple_bundle_id: str
    web_origin: str  # e.g. https://dollarguru.example.ts.net
    webauthn_rp_id: str  # the origin's host
    apple_web_services_id: str | None = None
    environment: Environment = Environment.PROD
    signup: SignupMode = SignupMode.OPEN
    max_owned_households: int = 3
    invites: bool = False  # off until every phone has the screens to join (M1.12 §10)
    policy: SessionPolicy = field(default_factory=SessionPolicy)

    @property
    def app_id(self) -> bytes:
        return app_id_hash(self.apple_team_id, self.apple_bundle_id)

    @property
    def app_audiences(self) -> frozenset[str]:
        return frozenset({self.apple_bundle_id})

    @property
    def web_audiences(self) -> frozenset[str]:
        return frozenset({self.apple_web_services_id} if self.apple_web_services_id else set())

    @property
    def is_dev(self) -> bool:
        return self.environment is Environment.DEV


@dataclass(frozen=True, slots=True)
class Tx:
    """One dg_app transaction: repository plus audit/outbox recorder."""

    repo: IdentityRepository
    record: Recorder


class Scopes(Protocol):
    def user(self, user_id: UUID) -> AbstractAsyncContextManager[Tx]: ...

    def household(self, household_id: UUID, user_id: UUID) -> AbstractAsyncContextManager[Tx]: ...


@dataclass(frozen=True, slots=True)
class IdentityDeps:
    config: IdentityConfig
    clock: Clock
    ids: IdGenerator
    lookup: AuthLookup
    scopes: Scopes
    apple: AppleTokenVerifier
    attest: AppAttestVerifier
    passkeys: PasskeyVerifier
    limiter: RateLimiter
    random_bytes: Callable[[int], bytes]
