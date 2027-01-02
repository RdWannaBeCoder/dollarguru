"""The console pages for members, joining, activity and switching households (M1.12 §8)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

import pytest

from integration.test_console import csrf
from integration.test_identity_console import sign_out, web_sign_in
from integration.test_members import call, enter, signed_in, user_id, waiting
from support.db import Households, Urls
from support.identity_app import Phone, World, world

MEMBERS = "/console/members"


@pytest.fixture
def w(urls: Urls, households: Households) -> Iterator[World]:
    with world(urls, invites=True) as made:
        yield made


def post(w: World, path: str, status: int = 303, **data: Any) -> Any:
    r = w.client.post(path, data=data, headers=csrf(w), follow_redirects=False)
    assert r.status_code == status, (path, r.text)
    return r


def page(w: World, path: str = MEMBERS, status: int = 200) -> str:
    r = w.client.get(path, follow_redirects=False)
    assert r.status_code == status, (path, r.text)
    return r.text


def owner(w: World, name: str = "Maple Street") -> Phone:
    """An owner with a phone, also signed in to the console in that household."""
    alex = signed_in(w)
    assert alex.create_household(name).status_code == 201
    web_sign_in(w, alex.sub)
    return alex


def code_in(text: str) -> str:
    found = re.search(r"[0-9A-Z]{4}(?:-[0-9A-Z]{4}){3}", text)
    assert found, text
    return found[0]


def invite(w: World, **changes: Any) -> str:
    form = {"who": "new", "display_name": "Robin", "relationship": "partner", "role": "adult"}
    return code_in(post(w, f"{MEMBERS}/invite", 200, **{**form, **changes}).text)


def joined(w: World, alex: Phone, **changes: Any) -> Phone:
    robin = signed_in(w)
    call(robin, "POST", "/v1/join", body={"code": invite(w, **changes)})
    found = waiting(alex)
    post(w, f"{MEMBERS}/invitations/{found['id']}/confirm", match_number=found["match_number"])
    enter(robin)
    return robin


def test_inviting_and_letting_in(w: World) -> None:
    alex = owner(w)
    assert "What they will see" in page(w)
    code = invite(w)
    assert code not in page(w)
    robin = signed_in(w)
    call(robin, "POST", "/v1/join", body={"code": code})
    found = waiting(alex)
    shown = page(w)
    assert found["match_number"] in shown
    wrong = "000000" if found["match_number"] != "000000" else "111111"
    path = f"{MEMBERS}/invitations/{found['id']}"
    assert "numbers differ" in post(w, f"{path}/confirm", 409, match_number=wrong).text
    post(w, f"{path}/confirm", match_number=found["match_number"])
    shown = page(w)
    assert "Robin" in shown
    assert found["match_number"] not in shown
    # Someone who is a member already is not offered as a person to invite.
    assert f'value="{user_id(robin)}"' not in shown


def test_cancel_and_decline(w: World) -> None:
    alex = owner(w)
    invite(w)
    [sent] = call(alex, "GET", "/v1/invitations")["invitations"]
    post(w, f"{MEMBERS}/invitations/{sent['id']}/cancel")
    call(signed_in(w), "POST", "/v1/join", body={"code": invite(w)})
    post(w, f"{MEMBERS}/invitations/{waiting(alex)['id']}/decline")
    states = {i["status"] for i in call(alex, "GET", "/v1/invitations")["invitations"]}
    assert states == {"cancelled", "declined"}


def test_roles_and_removing(w: World) -> None:
    alex = owner(w)
    robin = user_id(joined(w, alex))
    post(w, f"{MEMBERS}/{robin}/role", role="viewer")
    assert {m["role"] for m in call(alex, "GET", "/v1/members")["members"]} == {"owner", "viewer"}
    # Removing needs the box ticked, also when the browser didn't check it.
    assert "Nothing was changed" in post(w, f"{MEMBERS}/{robin}/remove", 422).text
    post(w, f"{MEMBERS}/{robin}/remove", sure="on")
    found = call(alex, "GET", "/v1/members")
    assert [m["display_name"] for m in found["members"]] == ["Alex Tester"]
    assert "Left" in page(w)
    me = user_id(alex)
    assert "at least one owner" in post(w, f"{MEMBERS}/{me}/remove", 409, sure="on").text


def test_an_old_sign_in_must_confirm_first(w: World) -> None:
    alex = owner(w)
    w.clock.advance(minutes=6)
    shown = page(w)
    assert "/console/step-up?next=/console/members" in shown
    assert f"{MEMBERS}/invite" not in shown
    r = post(w, f"{MEMBERS}/invite", who="new", display_name="X", relationship="other",
             role="adult")  # fmt: skip
    assert r.headers["location"] == "/console/step-up?next=/console/members"
    post(w, f"{MEMBERS}/{user_id(alex)}/role", role="adult")
    post(w, f"{MEMBERS}/{user_id(alex)}/remove", sure="on")
    post(w, f"{MEMBERS}/delete-household", sure="on")
    found = call(alex, "GET", "/v1/members")
    assert [m["role"] for m in found["members"]] == ["owner"]
    assert call(alex, "GET", "/v1/invitations")["invitations"] == []


def test_others_see_who_belongs_and_can_only_leave(w: World) -> None:
    alex = owner(w)
    robin = joined(w, alex)
    alexs = user_id(alex)
    sign_out(w)
    web_sign_in(w, robin.sub)
    shown = page(w)
    assert "Alex Tester" in shown
    assert f"{MEMBERS}/invite" not in shown
    assert f"{MEMBERS}/{alexs}/remove" not in shown
    post(w, f"{MEMBERS}/{alexs}/remove", 403, sure="on")
    post(w, f"{MEMBERS}/{alexs}/role", 403, role="viewer")
    post(w, f"{MEMBERS}/invite", 403, who="new", display_name="X", relationship="other",
         role="owner")  # fmt: skip
    r = post(w, f"{MEMBERS}/{user_id(robin)}/remove", sure="on")
    assert r.headers["location"] == "/console"
    assert "not in a household yet" in page(w, "/console")


def test_joining_and_switching_in_the_console(w: World) -> None:
    alex = owner(w, "Maple Street")
    code = invite(w)
    robin = signed_in(w)
    sign_out(w)
    web_sign_in(w, robin.sub)
    assert "/console/join" in page(w, "/console")
    assert "/console/join" in page(w, MEMBERS)
    assert "not valid" in post(w, "/console/join", 404, code="ABCD-EFGH-JKMN-PQRS").text
    post(w, "/console/join", code=code)
    shown = page(w, "/console/join")
    found = waiting(alex)
    assert found["match_number"] in shown
    assert "Maple Street" in shown
    assert "Alex Tester" in shown
    call(alex, "POST", f"/v1/invitations/{found['id']}/confirm", 200,
         {"match_number": found["match_number"]})  # fmt: skip
    maple = call(alex, "GET", "/v1/household")["id"]
    assert maple in page(w, "/console/join")
    post(w, "/console/household/select", household_id=maple)
    assert "Maple Street" in page(w, "/console/household")

    other = robin.create_household("Cottage").json()["id"]
    assert "Cottage" in page(w, "/console")
    post(w, "/console/household/select", household_id=other)
    assert "Cottage" in page(w, "/console/household")
    theirs = signed_in(w).create_household("Strangers").json()["id"]
    post(w, "/console/household/select", 404, household_id=theirs)
    post(w, "/console/household/select", 422, household_id="x")


def test_deleting_a_household_made_by_mistake(w: World) -> None:
    alex = owner(w)
    post(w, f"{MEMBERS}/delete-household", 422)
    r = post(w, f"{MEMBERS}/delete-household", sure="on")
    assert r.headers["location"] == "/console"
    assert call(alex, "GET", "/v1/me")["memberships"] == []


def test_activity_reads_as_sentences_with_pages(w: World) -> None:
    alex = owner(w)
    joined(w, alex)
    shown = page(w, "/console/household/activity")
    assert "Invited someone" in shown
    assert "Let someone into the household" in shown
    assert "Older" not in shown
    for n in range(50):
        call(alex, "PATCH", "/v1/household", body={"name": f"Home {n}"})
    shown = page(w, "/console/household/activity")
    assert "Invited someone" not in shown
    older = re.search(r'href="(\?before=\d+)"', shown)
    assert older
    assert "Invited someone" in page(w, f"/console/household/activity{older[1]}")


def test_inviting_switched_off(urls: Urls, households: Households) -> None:
    with world(urls) as w:
        owner(w)
        shown = page(w)
        assert "not switched on" in shown
        assert f"{MEMBERS}/invite" not in shown
        form = {"who": "new", "display_name": "X", "relationship": "other", "role": "adult"}
        assert post(w, f"{MEMBERS}/invite", 403, **form)


def test_bad_forms_change_nothing(w: World) -> None:
    alex = owner(w)
    for bad in ({"role": "advisor"}, {"who": "nonsense"}, {"display_name": ""},
                {"relationship": "self"}):  # fmt: skip
        form = {"who": "new", "display_name": "X", "relationship": "other", "role": "adult"}
        post(w, f"{MEMBERS}/invite", 422, **{**form, **bad})
    post(w, f"{MEMBERS}/{user_id(alex)}/role", 422, role="boss")
    assert call(alex, "GET", "/v1/invitations")["invitations"] == []
