"""Households, people, consents and idempotency through the API (M0.4 §3.2, §4.5)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast

import psycopg
import pytest
from psycopg import errors

from dollarguru.contexts.identity.domain.household import SignupMode
from support.db import Households, Urls, one, scoped
from support.identity_app import Phone, World, world


@pytest.fixture
def w(urls: Urls, households: Households) -> Iterator[World]:
    # Rivera's platform rows include the currency table, which M0.5 seeds in production.
    with world(urls) as made:
        yield made


def owner(w: World, name: str = "Test household") -> Phone:
    phone = w.phone()
    phone.sign_in()
    r = phone.create_household(name, me={"birth_date": "1984-02-03"})
    assert r.status_code == 201, r.text
    return phone


class TestCreateHousehold:
    def test_creates_household_owner_membership_and_self_person(self, w: World) -> None:
        phone = owner(w)
        me = w.client.get("/v1/me", headers=phone.headers).json()
        assert me["next"] is None
        assert [m["role"] for m in me["memberships"]] == ["owner"]
        household = w.client.get("/v1/household", headers=phone.headers).json()
        assert household["base_currency"] == "CAD"
        assert household["home_jurisdiction"] == "CA-ON"
        people = w.client.get("/v1/persons", headers=phone.headers).json()
        assert len(people) == 1
        assert people[0]["relationship"] == "self"
        assert people[0]["display_name"] == "Alex Tester"
        assert people[0]["birth_date"] == "1984-02-03"
        assert people[0]["is_tax_filer"] is True
        with psycopg.connect(w.urls.admin) as conn:
            hh = me["current_household_id"]
            assert (
                one(
                    conn,
                    "SELECT count(*) FROM audit_log WHERE household_id = %s "
                    "AND action = 'household.created'",
                    (hh,),
                )
                == 1
            )
            assert (
                one(
                    conn,
                    "SELECT count(*) FROM outbox_event WHERE household_id = %s "
                    "AND type = 'HouseholdCreated'",
                    (hh,),
                )
                == 1
            )

    def test_household_routes_need_a_household(self, w: World) -> None:
        phone = w.phone()
        phone.sign_in()
        r = w.client.get("/v1/persons", headers=phone.headers)
        assert r.status_code == 409
        assert r.json()["code"] == "household_required"

    def test_a_user_can_own_several_households_and_switch(self, w: World) -> None:
        phone = owner(w, "First")
        second = phone.create_household("Second").json()
        me = w.client.get("/v1/me", headers=phone.headers).json()
        assert me["current_household_id"] == second["id"]
        first_id = next(
            m["household_id"] for m in me["memberships"] if m["household_name"] == "First"
        )
        r = w.client.post(
            "/v1/session/household", json={"household_id": first_id}, headers=phone.headers
        )
        assert r.status_code == 200
        assert w.client.get("/v1/household", headers=phone.headers).json()["name"] == "First"

    def test_cannot_select_a_household_one_is_not_in(self, w: World) -> None:
        a, b = owner(w), owner(w)
        theirs = w.client.get("/v1/household", headers=b.headers).json()["id"]
        r = w.client.post("/v1/session/household", json={"household_id": theirs}, headers=a.headers)
        assert r.status_code == 404

    def test_owned_household_limit(self, urls: Urls, households: Households) -> None:
        with world(urls, max_owned_households=1) as w:
            phone = owner(w)
            r = phone.create_household("Another")
            assert r.status_code == 403
            assert r.json()["code"] == "household_limit_reached"

    def test_signup_can_be_paused(self, urls: Urls, households: Households) -> None:
        with world(urls, signup=SignupMode.PAUSED) as w:
            phone = w.phone()
            phone.sign_in()
            r = phone.create_household()
            assert r.status_code == 403
            assert r.json()["code"] == "signup_paused"

    def test_unsupported_currency_and_jurisdiction(self, w: World) -> None:
        phone = w.phone()
        phone.sign_in()
        assert phone.create_household(base_currency="USD").status_code == 422
        assert phone.create_household(home_jurisdiction="US-NY").status_code == 422

    def test_idempotency_key_replays_the_first_response(self, w: World) -> None:
        phone = w.phone()
        phone.sign_in()
        headers = {**phone.headers, "Idempotency-Key": "create-household-0001"}
        first = w.client.post("/v1/households", json={"name": "Once"}, headers=headers)
        again = w.client.post("/v1/households", json={"name": "Once"}, headers=headers)
        assert first.status_code == again.status_code == 201
        assert first.json() == again.json()
        assert len(w.client.get("/v1/me", headers=phone.headers).json()["memberships"]) == 1
        other = w.client.post("/v1/households", json={"name": "Different"}, headers=headers)
        assert other.status_code == 422
        assert other.json()["code"] == "idempotency_key_invalid"

    def test_rename(self, w: World) -> None:
        phone = owner(w)
        r = w.client.patch(
            "/v1/household", json={"name": "  Renamed   home "}, headers=phone.headers
        )
        assert r.status_code == 200
        assert r.json()["name"] == "Renamed home"


class TestPersons:
    def test_owner_adds_and_edits_people(self, w: World) -> None:
        phone = owner(w)
        r = w.client.post(
            "/v1/persons",
            json={"display_name": "Kid One", "birth_date": "2015-06-01", "relationship": "child"},
            headers=phone.headers,
        )
        assert r.status_code == 201, r.text
        kid = r.json()
        assert kid["user_id"] is None
        r = w.client.patch(
            f"/v1/persons/{kid['id']}", json={"birth_date": None}, headers=phone.headers
        )
        assert r.json()["birth_date"] is None
        r = w.client.patch(
            f"/v1/persons/{kid['id']}", json={"display_name": "Kid"}, headers=phone.headers
        )
        assert r.json()["display_name"] == "Kid"
        assert r.json()["birth_date"] is None

    def test_self_and_future_birth_dates_are_refused(self, w: World) -> None:
        phone = owner(w)
        r = w.client.post(
            "/v1/persons",
            json={"display_name": "Me again", "relationship": "self"},
            headers=phone.headers,
        )
        assert r.status_code == 422
        r = w.client.post(
            "/v1/persons",
            json={"display_name": "Future", "birth_date": "2030-01-01", "relationship": "child"},
            headers=phone.headers,
        )
        assert r.status_code == 422

    def test_another_households_person_is_not_found(self, w: World) -> None:
        a, b = owner(w), owner(w)
        theirs = w.client.get("/v1/persons", headers=b.headers).json()[0]["id"]
        r = w.client.patch(f"/v1/persons/{theirs}", json={"display_name": "x"}, headers=a.headers)
        assert r.status_code == 404


class TestConsents:
    def test_grant_revoke_and_regrant(self, w: World) -> None:
        phone = owner(w)
        me = w.client.get("/v1/persons", headers=phone.headers).json()[0]["id"]
        r = w.client.post(
            "/v1/consents", json={"person_id": me, "kind": "ai_access"}, headers=phone.headers
        )
        assert r.status_code == 201, r.text
        first = r.json()
        dup = w.client.post(
            "/v1/consents", json={"person_id": me, "kind": "ai_access"}, headers=phone.headers
        )
        assert dup.status_code == 409
        r = w.client.post(f"/v1/consents/{first['id']}/revoke", headers=phone.headers)
        assert r.status_code == 200
        assert r.json()["revoked_at"] is not None
        again = w.client.post(f"/v1/consents/{first['id']}/revoke", headers=phone.headers)
        assert again.status_code == 409
        regrant = w.client.post(
            "/v1/consents", json={"person_id": me, "kind": "ai_access"}, headers=phone.headers
        )
        assert regrant.status_code == 201
        assert regrant.json()["id"] != first["id"]
        history = w.client.get("/v1/consents", headers=phone.headers).json()
        assert [c["revoked_at"] is None for c in history] == [False, True]
        hh = w.client.get("/v1/household", headers=phone.headers).json()["id"]
        with psycopg.connect(w.urls.admin) as conn:
            types = [
                r[0]
                for r in conn.execute(
                    "SELECT type FROM outbox_event "
                    "WHERE household_id = %s AND aggregate = 'consent' ORDER BY id",
                    (hh,),
                ).fetchall()
            ]
        assert types == ["ConsentGranted", "ConsentRevoked", "ConsentGranted"]

    def test_advisor_share_cannot_be_granted_yet(self, w: World) -> None:
        phone = owner(w)
        r = w.client.post("/v1/consents", json={"kind": "advisor_share"}, headers=phone.headers)
        assert r.status_code == 422


class TestClaudeCategoriesConsent:
    """M1.8 §3.5: each person agrees for themselves, on an endpoint of its own."""

    PATH = "/v1/consents/claude-categories"

    def test_agree_and_withdraw(self, w: World) -> None:
        phone = owner(w)

        def put(agreed: bool) -> dict[str, Any]:
            r = w.client.put(self.PATH, json={"agreed": agreed}, headers=phone.headers)
            assert r.status_code == 200, r.text
            return cast("dict[str, Any]", r.json())

        before = w.client.get(self.PATH, headers=phone.headers).json()
        assert (before["agreed"], before["everyone_agreed"]) == (False, False)
        assert put(False)["agreed"] is False
        on = put(True)
        assert (on["agreed"], on["everyone_agreed"]) == (True, True)
        assert put(True) == on  # asking twice records one consent
        assert w.client.get("/v1/consents", headers=phone.headers).json() == []

        hh = w.client.get("/v1/household", headers=phone.headers).json()["id"]
        with psycopg.connect(w.urls.admin) as conn:
            rows = conn.execute("SELECT id FROM consent WHERE household_id = %s", (hh,)).fetchall()
        assert len(rows) == 1
        # Older clients can't read this kind, so the general endpoint refuses and changes nothing.
        r = w.client.post(f"/v1/consents/{rows[0][0]}/revoke", headers=phone.headers)
        assert r.status_code == 422
        assert w.client.get(self.PATH, headers=phone.headers).json()["agreed"] is True
        off = put(False)
        assert off["agreed"] is False
        assert off["people"][0]["agreed_at"] is None


class TestDatabaseRules:
    """Constraints that hold whatever the application does (docs/specs/M0.4.md §4.4)."""

    def test_the_last_owner_cannot_leave_or_be_demoted(self, w: World) -> None:
        phone = owner(w)
        me = w.client.get("/v1/me", headers=phone.headers).json()
        hh, user = me["current_household_id"], me["user"]["id"]
        for stmt in (
            "UPDATE membership SET role = 'adult' WHERE household_id = %s",
            "DELETE FROM membership WHERE household_id = %s",
        ):
            with pytest.raises(errors.CheckViolation), scoped(w.urls.app, hh, user) as conn:
                conn.execute(stmt, (hh,))  # type: ignore[arg-type]

    def test_consents_cannot_be_deleted_or_edited(self, w: World) -> None:
        phone = owner(w)
        me = w.client.get("/v1/me", headers=phone.headers).json()
        hh = me["current_household_id"]
        person = w.client.get("/v1/persons", headers=phone.headers).json()[0]["id"]
        consent = w.client.post(
            "/v1/consents",
            json={"person_id": person, "kind": "account_access"},
            headers=phone.headers,
        ).json()["id"]
        with pytest.raises(errors.InsufficientPrivilege), scoped(w.urls.app, hh) as conn:
            conn.execute("DELETE FROM consent WHERE id = %s", (consent,))
        with pytest.raises(errors.CheckViolation), scoped(w.urls.app, hh, me["user"]["id"]) as conn:
            conn.execute("UPDATE consent SET kind = 'ai_access' WHERE id = %s", (consent,))

    def test_a_session_cannot_bind_to_a_household_its_user_is_not_in(self, w: World) -> None:
        a, b = owner(w), owner(w)
        a_me = w.client.get("/v1/me", headers=a.headers).json()
        b_hh = w.client.get("/v1/me", headers=b.headers).json()["current_household_id"]
        with (
            pytest.raises(errors.ForeignKeyViolation),
            scoped(w.urls.app, user=a_me["user"]["id"]) as conn,
        ):
            conn.execute("UPDATE auth_session SET household_id = %s", (b_hh,))
