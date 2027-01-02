"""Inviting, joining, roles and leaving through the API (docs/specs/M1.12.md §4)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from psycopg import errors

from support.db import Households, Urls, one, scoped
from support.identity_app import Phone, World, world


@pytest.fixture
def w(urls: Urls, households: Households) -> Iterator[World]:
    with world(urls, invites=True) as made:
        yield made


def call(p: Phone, method: str, path: str, status: int = 200, body: Any = None) -> Any:
    r = p.w.client.request(method, path, json=body, headers=p.headers)
    assert r.status_code == status, r.text
    return r.json() if r.content else None


def signed_in(w: World) -> Phone:
    phone = w.phone()
    phone.sign_in()
    return phone


def owner(w: World, name: str = "Test household") -> Phone:
    phone = signed_in(w)
    assert phone.create_household(name).status_code == 201
    return phone


def invite(p: Phone, **changes: Any) -> dict[str, Any]:
    body = {"display_name": "Robin", "relationship": "partner", "role": "adult", **changes}
    return call(p, "POST", "/v1/invitations", 201, body)


def waiting(p: Phone) -> dict[str, Any]:
    [found] = [
        i for i in call(p, "GET", "/v1/invitations")["invitations"] if i["status"] == "waiting"
    ]
    return found


def joined(p: Phone, **changes: Any) -> Phone:
    """A second person in `p`'s household, acting in it."""
    made, guest = invite(p, **changes), signed_in(p.w)
    call(guest, "POST", "/v1/join", body={"code": made["code"]})
    confirm(p)
    enter(guest)
    return guest


def confirm(p: Phone, status: int = 200) -> Any:
    found = waiting(p)
    return call(
        p, "POST", f"/v1/invitations/{found['id']}/confirm", status,
        {"match_number": found["match_number"]},
    )  # fmt: skip


def enter(p: Phone) -> None:
    hh = call(p, "GET", "/v1/join")["requests"][0]["household_id"]
    call(p, "POST", "/v1/session/household", body={"household_id": hh})


def user_id(p: Phone) -> str:
    return str(call(p, "GET", "/v1/me")["user"]["id"])


def household_id(p: Phone) -> uuid.UUID:
    return uuid.UUID(call(p, "GET", "/v1/household")["id"])


def members(p: Phone) -> dict[str, str]:
    return {m["display_name"]: m["role"] for m in call(p, "GET", "/v1/members")["members"]}


class TestJoining:
    def test_access_starts_only_when_the_owner_confirms(self, w: World) -> None:
        alex = owner(w, "Maple Street")
        made = invite(alex)
        assert len(made["code"].replace("-", "")) == 16
        robin = signed_in(w)
        # Typed by hand: lower case, spaces, and letters that look like digits.
        typed = made["code"].lower().replace("-", " ").replace("0", "o").replace("1", "l")
        asked = call(robin, "POST", "/v1/join", body={"code": typed})
        assert asked["household_name"] == "Maple Street"
        assert asked["invited_by"] == "Alex Tester"
        assert (asked["status"], asked["role"]) == ("waiting", "adult")
        assert asked["household_id"] is None
        assert asked["match_number"] == waiting(alex)["match_number"]

        hh = str(household_id(alex))
        assert call(robin, "GET", "/v1/me")["memberships"] == []
        call(robin, "POST", "/v1/session/household", 404, {"household_id": hh})
        assert members(alex) == {"Alex Tester": "owner"}

        confirm(alex)
        [now] = call(robin, "GET", "/v1/join")["requests"]
        assert (now["status"], now["household_id"]) == ("confirmed", hh)
        enter(robin)
        assert members(robin) == {"Alex Tester": "owner", "Robin": "adult"}
        people = call(robin, "GET", "/v1/persons")
        assert [p["relationship"] for p in people] == ["self", "partner"]

    def test_the_code_is_shown_once_and_only_its_hash_is_kept(self, w: World) -> None:
        alex = owner(w)
        made = invite(alex)
        listed = call(alex, "GET", "/v1/invitations")
        assert made["code"] not in str(listed)
        plain = made["code"].replace("-", "")
        with psycopg.connect(w.urls.admin) as c:
            for table in ("household_invitation", "idempotency_key", "audit_log", "outbox_event"):
                rows = c.execute(f"SELECT to_jsonb(t)::text FROM {table} t").fetchall()  # type: ignore[arg-type]
                assert not [r for r in rows if plain in r[0].replace("-", "")], table

    def test_wrong_used_expired_and_cancelled_codes_answer_the_same(self, w: World) -> None:
        alex = owner(w)
        used, cancelled = invite(alex), invite(alex)
        first, late = signed_in(w), signed_in(w)
        call(first, "POST", "/v1/join", body={"code": used["code"]})
        # Asking again with the same code is the same request, for the same person only.
        call(first, "POST", "/v1/join", body={"code": used["code"]})
        assert len(call(first, "GET", "/v1/join")["requests"]) == 1
        call(alex, "DELETE", f"/v1/invitations/{cancelled['id']}", 204)
        answers = [
            call(late, "POST", "/v1/join", 404, {"code": c})
            for c in (used["code"], cancelled["code"], "ABCD-EFGH-JKMN-PQRS", "short")
        ]
        expired = invite(alex)
        w.clock.advance(days=7, seconds=1)
        late = signed_in(w)
        answers.append(call(late, "POST", "/v1/join", 404, {"code": expired["code"]}))
        assert all(a == answers[0] for a in answers), answers
        assert answers[0]["code"] == "invitation_not_valid"

    def test_attempts_are_limited(self, w: World) -> None:
        guess = signed_in(w)
        codes = [
            w.client.post(
                "/v1/join", json={"code": "ABCD-EFGH-JKMN-PQRS"}, headers=guess.headers
            ).status_code
            for _ in range(12)
        ]
        assert codes[0] == 404
        assert codes[-1] == 429

    def test_the_owner_must_confirm_the_number_on_the_other_phone(self, w: World) -> None:
        alex, robin = owner(w), signed_in(w)
        made = invite(alex)
        call(robin, "POST", "/v1/join", body={"code": made["code"]})
        found = waiting(alex)
        wrong = "000000" if found["match_number"] != "000000" else "000001"
        path = f"/v1/invitations/{made['id']}"
        call(alex, "POST", f"{path}/confirm", 409, {"match_number": wrong})
        call(alex, "POST", f"{path}/decline", 200)
        call(alex, "POST", f"{path}/confirm", 409, {"match_number": found["match_number"]})
        assert call(robin, "GET", "/v1/join")["requests"][0]["status"] == "declined"
        assert members(alex) == {"Alex Tester": "owner"}

    def test_a_listed_person_gets_their_sign_in(self, w: World) -> None:
        alex = owner(w)
        sam = call(alex, "POST", "/v1/persons", 201,
                   {"display_name": "Sam", "relationship": "partner"})  # fmt: skip
        joined(alex, person_id=sam["id"])
        people = {p["id"]: p for p in call(alex, "GET", "/v1/persons")}
        assert len(people) == 2
        assert people[sam["id"]]["user_id"] is not None
        # The place is taken now.
        call(alex, "POST", "/v1/invitations", 409,
             {"person_id": sam["id"], "role": "adult"})  # fmt: skip

    def test_someone_with_a_household_of_their_own_can_still_join(self, w: World) -> None:
        alex, robin = owner(w), owner(w, "By mistake")
        made = invite(alex)
        call(robin, "POST", "/v1/join", body={"code": made["code"]})
        confirm(alex)
        assert len(call(robin, "GET", "/v1/me")["memberships"]) == 2
        call(robin, "DELETE", "/v1/household", 204)
        assert len(call(robin, "GET", "/v1/me")["memberships"]) == 1

    def test_inviting_is_off_until_switched_on(self, urls: Urls, households: Households) -> None:
        with world(urls) as off:
            alex = owner(off)
            r = call(alex, "POST", "/v1/invitations", 403,
                     {"display_name": "R", "relationship": "partner", "role": "adult"})  # fmt: skip
            assert r["code"] == "invites_off"
            assert call(alex, "GET", "/v1/invitations")["enabled"] is False

    @pytest.mark.parametrize("role", ["adult", "viewer"])
    def test_only_owners_invite_remove_and_change_roles(self, w: World, role: str) -> None:
        alex = owner(w)
        robin = joined(alex, role=role)
        made = invite(alex)
        body = {"display_name": "X", "relationship": "other", "role": "viewer"}
        call(robin, "POST", "/v1/invitations", 403, body)
        call(robin, "GET", "/v1/invitations", 403)
        call(robin, "DELETE", f"/v1/invitations/{made['id']}", 403)
        call(robin, "POST", f"/v1/invitations/{made['id']}/decline", 403)
        call(robin, "PATCH", f"/v1/members/{user_id(robin)}", 403, {"role": "owner"})
        call(robin, "DELETE", f"/v1/members/{user_id(alex)}", 403)
        call(robin, "DELETE", "/v1/household", 403)

    def test_another_households_invitation_and_member_are_not_found(self, w: World) -> None:
        alex, other = owner(w), owner(w)
        made = invite(other)
        call(alex, "DELETE", f"/v1/invitations/{made['id']}", 404)
        call(alex, "POST", f"/v1/invitations/{made['id']}/confirm", 404, {"match_number": "123456"})
        call(alex, "PATCH", f"/v1/members/{user_id(other)}", 404, {"role": "viewer"})
        call(alex, "DELETE", f"/v1/members/{user_id(other)}", 404)


class TestRolesAndLeaving:
    def test_a_role_changes_what_someone_may_do_at_once(self, w: World) -> None:
        alex = owner(w)
        robin = joined(alex, role="viewer")
        body = {"name": "Mine"}
        call(robin, "POST", "/v1/categories", 403, {"name": "x", "group": "discretionary"})
        call(alex, "PATCH", f"/v1/members/{user_id(robin)}", 200, {"role": "owner"})
        call(robin, "PATCH", "/v1/household", 200, body)

    def test_the_last_owner_stays(self, w: World) -> None:
        alex = owner(w)
        robin = joined(alex)
        me = user_id(alex)
        for method, body in (("PATCH", {"role": "adult"}), ("DELETE", None)):
            r = call(alex, method, f"/v1/members/{me}", 409, body)
            assert r["code"] == "last_owner"
        call(alex, "PATCH", f"/v1/members/{user_id(robin)}", 200, {"role": "owner"})
        call(alex, "DELETE", f"/v1/members/{me}", 204)
        assert members(robin) == {"Robin": "owner"}

    def test_leaving_ends_access_at_once_and_keeps_the_history(self, w: World) -> None:
        alex = owner(w)
        robin = joined(alex)
        hh = str(household_id(alex))
        call(robin, "DELETE", f"/v1/members/{user_id(robin)}", 204)
        assert call(robin, "GET", "/v1/persons", 409)["code"] == "household_required"
        call(robin, "POST", "/v1/session/household", 404, {"household_id": hh})
        listed = call(alex, "GET", "/v1/members")
        assert [p["display_name"] for p in listed["left"]] == ["Robin"]
        with psycopg.connect(w.urls.admin) as c:
            assert one(c, "SELECT count(*) FROM outbox_event WHERE household_id = %s "
                          "AND type = 'MemberLeft'", (hh,)) == 1  # fmt: skip

    def test_consents_end_with_the_membership(self, w: World) -> None:
        alex = owner(w)
        robin = joined(alex)
        me = next(p["id"] for p in call(robin, "GET", "/v1/persons") if p["relationship"] != "self")
        for kind in ("account_access", "ai_access"):
            call(robin, "POST", "/v1/consents", 201, {"person_id": me, "kind": kind})
        call(robin, "PUT", "/v1/consents/claude-categories", 200, {"agreed": True})
        call(alex, "DELETE", f"/v1/members/{user_id(robin)}", 204)
        with psycopg.connect(w.urls.admin) as c:
            assert one(c, "SELECT count(*) FROM consent WHERE person_id = %s "
                          "AND revoked_at IS NULL", (me,)) == 0  # fmt: skip
        people = call(alex, "GET", "/v1/consents/claude-categories")["people"]
        assert [p["display_name"] for p in people] == ["Alex Tester"]

    def test_only_the_same_sign_in_gets_the_place_back(self, w: World) -> None:
        alex = owner(w)
        robin = joined(alex)
        place = next(
            p["id"] for p in call(alex, "GET", "/v1/persons") if p["relationship"] != "self"
        )
        call(alex, "DELETE", f"/v1/members/{user_id(robin)}", 204)
        made = invite(alex, person_id=place, role="viewer")
        r = call(signed_in(w), "POST", "/v1/join", 409, {"code": made["code"]})
        assert r["code"] == "other_sign_in"
        call(robin, "POST", "/v1/join", body={"code": made["code"]})
        confirm(alex)
        enter(robin)
        assert members(robin) == {"Alex Tester": "owner", "Robin": "viewer"}
        assert call(alex, "GET", "/v1/members")["left"] == []

    def test_coming_back_as_someone_new_still_finds_the_old_place(self, w: World) -> None:
        alex = owner(w)
        robin = joined(alex)
        call(alex, "DELETE", f"/v1/members/{user_id(robin)}", 204)
        made = invite(alex, display_name="Robin again")
        call(robin, "POST", "/v1/join", body={"code": made["code"]})
        confirm(alex)
        assert len(call(alex, "GET", "/v1/persons")) == 2

    def test_a_household_with_accounts_or_members_is_not_deleted(self, w: World) -> None:
        alex = owner(w)
        robin = joined(alex)
        assert call(alex, "DELETE", "/v1/household", 409)["code"] == "household_not_empty"
        call(alex, "DELETE", f"/v1/members/{user_id(robin)}", 204)
        call(alex, "POST", "/v1/accounts", 201, {
            "name": "Wallet", "kind": "cash", "currency": "CAD",
            "owners": [{"person_id": call(alex, "GET", "/v1/persons")[0]["id"],
                        "share_bps": 10_000}]})  # fmt: skip
        assert call(alex, "DELETE", "/v1/household", 409)["code"] == "household_not_empty"


class TestActivity:
    def test_it_says_who_did_what_to_whom(self, w: World) -> None:
        alex = owner(w, "Maple Street")
        robin = joined(alex)
        call(alex, "PATCH", f"/v1/members/{user_id(robin)}", 200, {"role": "viewer"})
        call(robin, "DELETE", f"/v1/members/{user_id(robin)}", 204)
        page = call(alex, "GET", "/v1/activity")
        told = [(e["by"], e["summary"], e["subject"]) for e in page["entries"]]
        assert told == [
            ("Robin", "Left the household", "Robin"),
            ("Alex Tester", "Changed someone's role", "Robin"),
            ("Alex Tester", "Let someone into the household", "Robin"),
            ("Robin", "Entered an invitation code", "Robin"),
            ("Alex Tester", "Invited someone", "Robin"),
            ("Alex Tester", "Created the household", None),
        ]
        assert page["next_cursor"] is None

    def test_pages_follow_on(self, w: World) -> None:
        alex = owner(w)
        for n in range(55):
            call(alex, "PATCH", "/v1/household", 200, {"name": f"Home {n}"})
        first = call(alex, "GET", "/v1/activity")
        rest = call(alex, "GET", f"/v1/activity?cursor={first['next_cursor']}")
        assert (len(first["entries"]), len(rest["entries"])) == (50, 6)
        assert rest["next_cursor"] is None


class TestDatabaseRules:
    """They hold whatever the application does."""

    def test_a_place_never_moves_to_another_sign_in(self, w: World) -> None:
        alex = owner(w)
        robin = joined(alex)
        hh = household_id(alex)
        for value in ("NULL", f"'{user_id(alex)}'"):
            with pytest.raises(errors.CheckViolation), scoped(w.urls.app, hh) as c:
                c.execute(
                    f"UPDATE person SET user_id = {value} WHERE user_id = %s",  # type: ignore[arg-type]
                    (user_id(robin),),
                )

    def test_nobody_but_an_owner_can_end_someone_elses_membership(self, w: World) -> None:
        alex = owner(w)
        robin = joined(alex)
        with (
            pytest.raises(errors.InsufficientPrivilege),
            scoped(w.urls.app, household_id(alex), uuid.UUID(user_id(robin))) as c,
        ):
            c.execute("SELECT * FROM app_end_membership(%s, now())", (user_id(alex),))

    def test_sign_in_role_reads_no_names(self, w: World) -> None:
        with pytest.raises(errors.InsufficientPrivilege), psycopg.connect(w.urls.auth) as c:
            c.execute("SELECT display_name FROM household_invitation")
