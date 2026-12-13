"""Console sign-in: Sign in with Apple on the web, step-up passkey enrolment, passkey login,
CSRF and cookie rules (M0.4 §3.3)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import psycopg
import pytest

from support.db import Households, Urls, one
from support.identity import ORIGIN, WEB_SERVICES_ID, SoftPasskey
from support.identity_app import World, world

ORIGIN_HEADER = {"Origin": ORIGIN}


@pytest.fixture
def w(urls: Urls, households: Households) -> Iterator[World]:
    with world(urls) as made:
        yield made


def web_sign_in(w: World, sub: str) -> None:
    start = w.client.get("/v1/console/apple/start", follow_redirects=False)
    assert start.status_code == 302, start.text
    query = parse_qs(urlsplit(start.headers["location"]).query)
    assert query["client_id"] == [WEB_SERVICES_ID]
    assert query["response_mode"] == ["form_post"]
    assert query["redirect_uri"] == [f"{ORIGIN}/v1/console/apple/callback"]
    token = w.apple.token(sub=sub, nonce=query["nonce"][0], aud=WEB_SERVICES_ID, iat=w.clock.now())
    done = w.client.post(
        "/v1/console/apple/callback",
        data={
            "id_token": token,
            "state": query["state"][0],
            "user": '{"name":{"firstName":"Web","lastName":"User"}}',
        },
        follow_redirects=False,
    )
    assert done.status_code == 303, done.text
    assert done.headers["location"] == "/console"
    cookie = next(
        c for c in done.headers.get_list("set-cookie") if c.startswith("__Host-dg_console=")
    )
    for flag in ("Secure", "HttpOnly", "SameSite=strict", "Path=/"):
        assert flag.lower() in cookie.lower()


def enrol(w: World, key: SoftPasskey, **create: object) -> int:
    options = w.client.post("/v1/console/passkeys/options", headers=ORIGIN_HEADER)
    if options.status_code != 200:
        return options.status_code
    credential = key.create(options.json(), **create)  # type: ignore[arg-type]
    return w.client.post(
        "/v1/console/passkeys/verify",
        json={"credential": credential, "name": "Laptop"},
        headers=ORIGIN_HEADER,
    ).status_code


def passkey_login(w: World, key: SoftPasskey, **get: Any) -> int:
    options = w.client.post("/v1/console/auth/options", headers=ORIGIN_HEADER).json()
    return w.client.post(
        "/v1/console/auth/verify",
        json={"credential": key.get(options, **get)},
        headers=ORIGIN_HEADER,
    ).status_code


def sign_out(w: World) -> None:
    assert w.client.post("/v1/console/sign-out", headers=ORIGIN_HEADER).status_code == 204
    w.client.cookies.clear()


class TestWebSignIn:
    def test_web_sign_in_creates_a_console_session(self, w: World) -> None:
        web_sign_in(w, "000000.web-user.0001")
        me = w.client.get("/v1/me")
        assert me.status_code == 200
        assert me.json()["user"]["display_name"] == "Web User"

    def test_state_must_match_the_cookie(self, w: World) -> None:
        start = w.client.get("/v1/console/apple/start", follow_redirects=False)
        nonce = parse_qs(urlsplit(start.headers["location"]).query)["nonce"][0]
        token = w.apple.token(sub="000000.x.1", nonce=nonce, aud=WEB_SERVICES_ID, iat=w.clock.now())
        r = w.client.post(
            "/v1/console/apple/callback",
            data={"id_token": token, "state": "forged"},
            follow_redirects=False,
        )
        assert r.status_code == 401

    def test_app_audience_is_not_accepted_on_the_web(self, w: World) -> None:
        start = w.client.get("/v1/console/apple/start", follow_redirects=False)
        q = parse_qs(urlsplit(start.headers["location"]).query)
        token = w.apple.token(sub="000000.x.2", nonce=q["nonce"][0], iat=w.clock.now())
        r = w.client.post(
            "/v1/console/apple/callback",
            data={"id_token": token, "state": q["state"][0]},
            follow_redirects=False,
        )
        assert r.status_code == 401

    def test_cookie_writes_need_the_console_origin(self, w: World) -> None:
        web_sign_in(w, "000000.web-user.0002")
        r = w.client.post(
            "/v1/households", json={"name": "x"}, headers={"Origin": "https://evil.example"}
        )
        assert r.status_code == 403
        assert r.json()["code"] == "bad_origin"
        assert w.client.post("/v1/households", json={"name": "x"}).status_code == 403  # no Origin
        assert (
            w.client.post("/v1/households", json={"name": "x"}, headers=ORIGIN_HEADER).status_code
            == 201
        )

    def test_console_sessions_go_idle(self, w: World) -> None:
        web_sign_in(w, "000000.web-user.0003")
        w.clock.advance(minutes=61)
        assert w.client.get("/v1/me").status_code == 401


class TestPasskeys:
    def test_enrol_then_log_in_with_the_passkey(self, w: World) -> None:
        key = SoftPasskey()
        web_sign_in(w, "000000.web-user.0010")
        assert enrol(w, key) == 201
        listed = w.client.get("/v1/console/passkeys").json()
        assert [p["name"] for p in listed] == ["Laptop"]
        sign_out(w)
        assert w.client.get("/v1/me").status_code == 401
        assert passkey_login(w, key) == 200
        assert w.client.get("/v1/me").json()["user"]["display_name"] == "Web User"

    def test_enrolment_needs_a_recent_sign_in(self, w: World) -> None:
        web_sign_in(w, "000000.web-user.0011")
        w.clock.advance(minutes=6)
        w.client.get("/v1/me")  # keep the session alive; step-up is what expired
        r = w.client.post("/v1/console/passkeys/options", headers=ORIGIN_HEADER)
        assert r.status_code == 403
        assert r.json()["code"] == "step_up_required"

    def test_app_tokens_cannot_enrol_passkeys(self, w: World) -> None:
        phone = w.phone()
        phone.sign_in()
        r = w.client.post("/v1/console/passkeys/options", headers=phone.headers)
        assert r.status_code == 403

    def test_login_without_user_verification_is_refused(self, w: World) -> None:
        key = SoftPasskey()
        web_sign_in(w, "000000.web-user.0012")
        assert enrol(w, key) == 201
        sign_out(w)
        assert passkey_login(w, key, uv=False) == 401

    def test_wrong_origin_is_refused(self, w: World) -> None:
        key = SoftPasskey()
        web_sign_in(w, "000000.web-user.0013")
        assert enrol(w, key, origin="https://evil.example") == 401

    def test_a_cloned_passkey_is_revoked(self, w: World) -> None:
        key = SoftPasskey()
        web_sign_in(w, "000000.web-user.0014")
        assert enrol(w, key) == 201
        sign_out(w)
        assert passkey_login(w, key, sign_count=5) == 200
        sign_out(w)
        assert passkey_login(w, key, sign_count=3) == 401  # went backwards: a clone
        assert passkey_login(w, key, sign_count=9) == 401  # and the credential is now revoked
        with psycopg.connect(w.urls.admin) as conn:
            assert (
                one(
                    conn,
                    "SELECT revoke_reason FROM webauthn_credential WHERE credential_id = %s",
                    (key.credential_id,),
                )
                == "sign_count_regressed"
            )

    def test_unknown_passkey_is_refused(self, w: World) -> None:
        assert passkey_login(w, SoftPasskey()) == 401

    def test_remove_a_passkey(self, w: World) -> None:
        key = SoftPasskey()
        web_sign_in(w, "000000.web-user.0015")
        assert enrol(w, key) == 201
        pid = w.client.get("/v1/console/passkeys").json()[0]["id"]
        assert (
            w.client.delete(f"/v1/console/passkeys/{pid}", headers=ORIGIN_HEADER).status_code == 204
        )
        sign_out(w)
        assert passkey_login(w, key) == 401


def test_pages_are_served_with_a_strict_csp(w: World) -> None:
    for path in ("/console", "/console/passkeys"):
        r = w.client.get(path)
        assert r.status_code == 200
        assert "script-src 'self'" in r.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert w.client.get("/console/console.js").headers["content-type"].startswith("text/javascript")
