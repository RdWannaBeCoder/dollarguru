"""An api app wired to the test database with a fake Apple, a fake App Attest CA and a
hand-moved clock, plus a scripted iPhone that signs in and refreshes like the real app."""

from __future__ import annotations

import base64
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from fastapi.testclient import TestClient

from dollarguru.contexts.identity.application.context import Environment, IdentityConfig
from dollarguru.contexts.identity.infrastructure.apple_jwks import (
    AppleIdentityTokenVerifier,
    AppleJwks,
)
from dollarguru.db.settings import DatabaseSettings
from dollarguru.entrypoints.api import create_app
from dollarguru.entrypoints.http.wiring import IdentitySetup
from support.db import Urls
from support.identity import (
    BUNDLE_ID,
    ORIGIN,
    RP_ID,
    TEAM_ID,
    WEB_SERVICES_ID,
    FakeApple,
    FakeAttestCA,
    FakeDevice,
    MutableClock,
    b64u,
    unb64u,
)


def config(**changes: Any) -> IdentityConfig:
    base: dict[str, Any] = {
        "apple_team_id": TEAM_ID,
        "apple_bundle_id": BUNDLE_ID,
        "web_origin": ORIGIN,
        "webauthn_rp_id": RP_ID,
        "apple_web_services_id": WEB_SERVICES_ID,
        "environment": Environment.TEST,
    }
    base.update(changes)
    return IdentityConfig(**base)


@dataclass
class World:
    client: TestClient
    apple: FakeApple
    ca: FakeAttestCA
    clock: MutableClock
    urls: Urls

    def phone(self, sub: str | None = None) -> Phone:
        return Phone(self, sub or f"000000.test-{uuid.uuid4().hex}.0001")


@contextmanager
def world(urls: Urls, **config_changes: Any) -> Iterator[World]:
    clock = MutableClock()
    apple = FakeApple()
    ca = FakeAttestCA()
    setup = IdentitySetup(
        config(**config_changes),
        clock=clock,
        apple=AppleIdentityTokenVerifier(AppleJwks(clock.now, fetch=apple.fetch)),
        attest_root=ca.root,
    )
    app = create_app(
        DatabaseSettings(
            app_url=urls.app, auth_url=urls.auth, ops_url=urls.ops, jobctl_url=urls.jobctl
        ),
        identity=setup,
    )
    with TestClient(app, base_url=ORIGIN) as client:
        yield World(client, apple, ca, clock, urls)


@dataclass
class Phone:
    """One iPhone install: an App Attest key and the tokens it holds."""

    w: World
    sub: str
    device: FakeDevice = field(init=False)
    access: str | None = None
    refresh_token: str | None = None
    device_id: str | None = None

    def __post_init__(self) -> None:
        self.device = FakeDevice(self.w.ca)

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access}"}

    def challenge(self) -> bytes:
        r = self.w.client.post("/v1/auth/challenge", json={"purpose": "apple_sign_in"})
        assert r.status_code == 200, r.text
        return unb64u(r.json()["challenge"])

    def sign_in_body(self, challenge: bytes, **token_changes: Any) -> dict[str, Any]:
        token_changes.setdefault("iat", self.w.clock.now())
        return {
            "identity_token": self.w.apple.token(
                sub=self.sub, challenge=challenge, **token_changes
            ),
            "challenge": b64u(challenge),
            "device": {
                "key_id": b64u(self.device.key_id),
                "attestation": b64u(self.device.attestation(challenge)),
                "name": "Test iPhone",
                "platform": "iOS 26",
            },
            "given_name": "Alex",
            "family_name": "Tester",
        }

    def sign_in(self, **token_changes: Any) -> dict[str, Any]:
        r = self.w.client.post(
            "/v1/auth/apple/sign-in", json=self.sign_in_body(self.challenge(), **token_changes)
        )
        assert r.status_code == 200, r.text
        body = r.json()
        self.access, self.refresh_token = body["access_token"], body["refresh_token"]
        self.device_id = body["device_id"]
        return body

    def refresh_body(self, token: str | None = None, **kw: Any) -> dict[str, Any]:
        token = token or self.refresh_token
        assert token
        assert self.device_id
        at = kw.pop("at", self.w.clock.now())
        return {
            "refresh_token": token,
            "device_id": self.device_id,
            "timestamp": at.isoformat(),
            "assertion": b64u(self.device.refresh_assertion(self.device_id, token, at, **kw)),
        }

    def refresh(self, token: str | None = None, **kw: Any) -> Any:
        r = self.w.client.post("/v1/auth/refresh", json=self.refresh_body(token, **kw))
        if r.status_code == 200:
            self.access, self.refresh_token = r.json()["access_token"], r.json()["refresh_token"]
        return r

    def create_household(self, name: str = "Test household", **extra: Any) -> Any:
        return self.w.client.post(
            "/v1/households", json={"name": name, **extra}, headers=self.headers
        )


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()
