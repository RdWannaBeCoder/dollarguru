"""Sign in with Apple + App Attest, sessions, refresh rotation and revocation (M0.4 §3.1, §4.2)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from datetime import timedelta

import psycopg
import pytest

from support.db import Households, Urls, one
from support.identity import FakeAttestCA, FakeDevice, b64u
from support.identity_app import Phone, World, world


@pytest.fixture
def w(urls: Urls, households: Households) -> Iterator[World]:
    # Rivera's platform rows include the currency table, which M0.5 seeds in production.
    with world(urls) as made:
        yield made


class TestAppleSignIn:
    def test_first_sign_in_creates_the_user_once(self, w: World) -> None:
        phone = w.phone()
        body = phone.sign_in()
        assert body["token_type"] == "Bearer"  # noqa: S105 - the OAuth token type, not a secret
        assert body["access_token"].startswith("dga_")
        assert body["refresh_token"].startswith("dgr_")
        assert body["me"]["next"] == "create_or_join_household"
        assert body["me"]["user"]["display_name"] == "Alex Tester"
        again = w.phone(phone.sub).sign_in()
        assert again["me"]["user"]["id"] == body["me"]["user"]["id"]
        with psycopg.connect(w.urls.admin) as conn:
            assert (
                one(conn, "SELECT count(*) FROM app_user WHERE apple_sub = %s", (phone.sub,)) == 1
            )
            assert (
                one(
                    conn,
                    "SELECT count(*) FROM auth_device d JOIN app_user u ON u.id = "
                    "d.user_id WHERE u.apple_sub = %s",
                    (phone.sub,),
                )
                == 2
            )

    def test_tokens_are_stored_only_as_hashes(self, w: World) -> None:
        phone = w.phone()
        body = phone.sign_in()
        with psycopg.connect(w.urls.admin) as conn:
            dump = str(conn.execute("SELECT * FROM auth_session").fetchall())
        assert body["access_token"] not in dump
        assert body["refresh_token"] not in dump

    def test_me_works_with_the_access_token(self, w: World) -> None:
        phone = w.phone()
        phone.sign_in()
        r = w.client.get("/v1/me", headers=phone.headers)
        assert r.status_code == 200
        assert r.json()["memberships"] == []

    @pytest.mark.parametrize(
        "change",
        [
            {"aud": "com.example.other"},
            {"iss": "https://evil.example"},
            {"lifetime": timedelta(minutes=-5)},
            {"nonce": "0" * 64},
            {"kid": "unknown-kid"},
        ],
        ids=["audience", "issuer", "expired", "nonce", "kid"],
    )
    def test_bad_identity_tokens_are_refused(self, w: World, change: dict[str, object]) -> None:
        phone = w.phone()
        r = w.client.post(
            "/v1/auth/apple/sign-in", json=phone.sign_in_body(phone.challenge(), **change)
        )
        assert r.status_code == 401
        assert r.json()["message"] in {"authentication failed", "sign in again"}

    def test_unsigned_and_hmac_tokens_are_refused(self, w: World) -> None:
        import jwt  # noqa: PLC0415

        phone = w.phone()
        challenge = phone.challenge()
        body = phone.sign_in_body(challenge)
        claims = jwt.decode(body["identity_token"], options={"verify_signature": False})
        for token in (
            jwt.encode(claims, key=None, algorithm="none"),  # pyright: ignore[reportArgumentType]
            jwt.encode(claims, key="x" * 32, algorithm="HS256", headers={"kid": w.apple.kid}),
        ):
            r = w.client.post("/v1/auth/apple/sign-in", json={**body, "identity_token": token})
            assert r.status_code == 401

    def test_a_challenge_is_single_use(self, w: World) -> None:
        phone = w.phone()
        challenge = phone.challenge()
        assert (
            w.client.post("/v1/auth/apple/sign-in", json=phone.sign_in_body(challenge)).status_code
            == 200
        )
        replay = w.client.post("/v1/auth/apple/sign-in", json=phone.sign_in_body(challenge))
        assert replay.status_code == 401

    def test_an_expired_challenge_is_refused(self, w: World) -> None:
        phone = w.phone()
        challenge = phone.challenge()
        w.clock.advance(minutes=6)
        r = w.client.post("/v1/auth/apple/sign-in", json=phone.sign_in_body(challenge))
        assert r.status_code == 401

    def test_unknown_kid_refetches_apple_keys_at_most_once_a_minute(self, w: World) -> None:
        phone = w.phone()
        phone.sign_in()
        fetches = w.apple.fetches
        for _ in range(3):
            body = phone.sign_in_body(phone.challenge(), kid="rotated-kid")
            assert w.client.post("/v1/auth/apple/sign-in", json=body).status_code == 401
        assert w.apple.fetches == fetches  # within the same minute: no refetch storm


class TestAppAttest:
    def _sign_in_with(
        self,
        w: World,
        phone: Phone,
        patch: dict[str, object] | Callable[[bytes], dict[str, object]],
    ) -> int:
        challenge = phone.challenge()
        body = phone.sign_in_body(challenge)
        changes = patch(challenge) if callable(patch) else patch
        body["device"] = {**body["device"], **changes}
        return w.client.post("/v1/auth/apple/sign-in", json=body).status_code

    def test_attestation_from_another_ca_is_refused(self, w: World) -> None:
        phone = w.phone()
        rogue = FakeAttestCA()
        status = self._sign_in_with(
            w, phone, lambda c: {"attestation": b64u(phone.device.attestation(c, issuer=rogue))}
        )
        assert status == 401

    def test_attestation_for_another_app_is_refused(self, w: World) -> None:
        phone = w.phone()
        other = FakeDevice(w.ca, bundle_id="com.example.clone")
        status = self._sign_in_with(
            w,
            phone,
            lambda c: {"attestation": b64u(phone.device.attestation(c, app_id=other.app_id))},
        )
        assert status == 401

    def test_attestation_over_another_challenge_is_refused(self, w: World) -> None:
        phone = w.phone()
        status = self._sign_in_with(
            w,
            phone,
            lambda c: {"attestation": b64u(phone.device.attestation(c, nonce_challenge=b"x" * 32))},
        )
        assert status == 401

    def test_nonzero_counter_is_refused(self, w: World) -> None:
        phone = w.phone()
        status = self._sign_in_with(
            w, phone, lambda c: {"attestation": b64u(phone.device.attestation(c, counter=3))}
        )
        assert status == 401

    def test_development_environment_is_refused_outside_dev(self, w: World) -> None:
        phone = w.phone()
        status = self._sign_in_with(
            w,
            phone,
            lambda c: {
                "attestation": b64u(phone.device.attestation(c, aaguid=b"appattestdevelop"))
            },
        )
        assert status == 401

    def test_key_id_must_match_the_attested_key(self, w: World) -> None:
        phone = w.phone()
        status = self._sign_in_with(w, phone, {"key_id": b64u(b"\x01" * 32)})
        assert status == 401

    def test_software_keys_are_refused_outside_dev(self, w: World) -> None:
        phone = w.phone()
        status = self._sign_in_with(w, phone, {"attestation": None, "public_key": b64u(b"x")})
        assert status == 401


class TestRefresh:
    def test_refresh_rotates_the_pair(self, w: World) -> None:
        phone = w.phone()
        phone.sign_in()
        old_access, old_refresh = phone.access, phone.refresh_token
        r = phone.refresh()
        assert r.status_code == 200, r.text
        assert phone.access != old_access
        assert phone.refresh_token != old_refresh
        assert (
            w.client.get("/v1/me", headers={"Authorization": f"Bearer {old_access}"}).status_code
            == 401
        )
        assert w.client.get("/v1/me", headers=phone.headers).status_code == 200

    def test_reuse_of_a_spent_refresh_token_revokes_the_family(self, w: World) -> None:
        phone = w.phone()
        phone.sign_in()
        spent = phone.refresh_token
        assert phone.refresh().status_code == 200
        w.clock.advance(seconds=30)  # past the retry grace
        r = phone.refresh(spent)
        assert r.status_code == 401
        assert r.json()["code"] == "refresh_reused"
        assert w.client.get("/v1/me", headers=phone.headers).status_code == 401
        assert phone.refresh().status_code == 401
        with psycopg.connect(w.urls.admin) as conn:
            assert (
                one(conn, "SELECT count(*) FROM audit_log WHERE action = 'auth.refresh_reuse'") >= 1
            )  # type: ignore[operator]

    def test_a_retry_inside_the_grace_window_gets_a_fresh_pair(self, w: World) -> None:
        phone = w.phone()
        phone.sign_in()
        spent = phone.refresh_token
        first = phone.refresh()
        assert first.status_code == 200
        lost_access = first.json()["access_token"]
        retry = phone.refresh(spent)  # the app never saw `first`
        assert retry.status_code == 200
        assert (
            w.client.get("/v1/me", headers={"Authorization": f"Bearer {lost_access}"}).status_code
            == 401
        )
        assert w.client.get("/v1/me", headers=phone.headers).status_code == 200

    def test_refresh_needs_the_device_key(self, w: World) -> None:
        phone = w.phone()
        phone.sign_in()
        thief = FakeDevice(w.ca)
        at = w.clock.now()
        body = phone.refresh_body()
        assert phone.device_id is not None
        assert phone.refresh_token is not None
        body["assertion"] = b64u(thief.refresh_assertion(phone.device_id, phone.refresh_token, at))
        r = w.client.post("/v1/auth/refresh", json=body)
        assert r.status_code == 401
        # A failed assertion revokes the device: even the real phone must sign in again.
        assert w.client.get("/v1/me", headers=phone.headers).status_code == 401

    def test_stale_timestamp_and_replayed_counter_are_refused(self, w: World) -> None:
        phone = w.phone()
        phone.sign_in()
        stale = phone.refresh_body(at=w.clock.now() - timedelta(minutes=5))
        assert w.client.post("/v1/auth/refresh", json=stale).status_code == 401

        other = w.phone()
        other.sign_in()
        assert other.refresh().status_code == 200
        replay = other.refresh_body(counter=1)  # counter 1 was already used
        assert w.client.post("/v1/auth/refresh", json=replay).status_code == 401

    def test_access_tokens_expire(self, w: World) -> None:
        phone = w.phone()
        phone.sign_in()
        w.clock.advance(minutes=16)
        assert w.client.get("/v1/me", headers=phone.headers).status_code == 401
        assert phone.refresh().status_code == 200
        assert w.client.get("/v1/me", headers=phone.headers).status_code == 200

    def test_refresh_tokens_expire_after_idle_period(self, w: World) -> None:
        phone = w.phone()
        phone.sign_in()
        w.clock.advance(days=31)
        r = phone.refresh()
        assert r.status_code == 401
        assert r.json()["code"] == "token_expired"


class TestRevocation:
    def test_sign_out_ends_the_device_session(self, w: World) -> None:
        phone = w.phone()
        phone.sign_in()
        assert w.client.post("/v1/auth/sign-out", headers=phone.headers).status_code == 204
        assert w.client.get("/v1/me", headers=phone.headers).status_code == 401
        assert phone.refresh().status_code == 401

    def test_a_lost_phone_is_revoked_from_another_device(self, w: World) -> None:
        lost = w.phone()
        lost.sign_in()
        current = w.phone(lost.sub)
        current.sign_in()
        devices = w.client.get("/v1/devices", headers=current.headers).json()
        assert len(devices) == 2
        r = w.client.delete(f"/v1/devices/{lost.device_id}", headers=current.headers)
        assert r.status_code == 204
        assert w.client.get("/v1/me", headers=lost.headers).status_code == 401
        assert w.client.get("/v1/me", headers=current.headers).status_code == 200

    def test_another_users_device_cannot_be_revoked(self, w: World) -> None:
        a, b = w.phone(), w.phone()
        a.sign_in()
        b.sign_in()
        r = w.client.delete(f"/v1/devices/{b.device_id}", headers=a.headers)
        assert r.status_code == 404
        assert w.client.get("/v1/me", headers=b.headers).status_code == 200

    def test_a_disabled_user_resolves_nothing(self, w: World) -> None:
        phone = w.phone()
        phone.sign_in()
        with psycopg.connect(w.urls.admin) as conn:
            conn.execute(
                "UPDATE app_user SET disabled_at = now() WHERE apple_sub = %s", (phone.sub,)
            )
        assert w.client.get("/v1/me", headers=phone.headers).status_code == 401
        assert phone.refresh().status_code == 401

    def test_garbage_tokens_get_401(self, w: World) -> None:
        for header in ("Bearer nonsense", "Bearer dga_" + "A" * 43, "Basic abc"):
            assert w.client.get("/v1/me", headers={"Authorization": header}).status_code == 401


def test_rate_limit_on_sign_in(w: World) -> None:
    phone = w.phone()
    codes = [
        w.client.post("/v1/auth/apple/sign-in", json=phone.sign_in_body(b"\x00" * 32)).status_code
        for _ in range(12)
    ]
    assert codes[-1] == 429


def test_tokens_never_reach_the_logs(w: World, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    phone = w.phone()
    body = phone.sign_in()
    logging.getLogger("test").info("token %s and %s", body["access_token"], body["refresh_token"])
    logging.getLogger("test").info("Authorization: Bearer %s", "abc.def.ghi")
    text = caplog.text
    assert body["access_token"] not in text
    assert body["refresh_token"] not in text
    assert "abc.def.ghi" not in text
    assert "[redacted]" in text
