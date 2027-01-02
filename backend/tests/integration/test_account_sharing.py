"""Changing who sees an account and who owns it (docs/specs/M1.12.md §3.1, §4.2)."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from alembic import command

from dollarguru.contexts.platform.domain.sync import SYNC_SCHEMA
from dollarguru.entrypoints.http.console_ui.security import csrf_token_for
from dollarguru.entrypoints.http.wiring import CONSOLE_COOKIE
from integration.test_identity_console import ORIGIN_HEADER, web_sign_in
from support.db import Households, Urls, alembic_config
from support.identity_app import World, world
from support.ledger_app import Ledger, ledger_app, uid


@pytest.fixture(scope="module")
def loaded(
    fresh_db_factory: Callable[[], Urls], household_loader: Callable[[Urls], Households]
) -> tuple[Urls, Households]:
    urls = fresh_db_factory()
    command.upgrade(alembic_config(urls.owner), "head")
    return urls, household_loader(urls)


@pytest.fixture
def alex(loaded: tuple[Urls, Households]) -> Iterator[Ledger]:
    with ledger_app(*loaded) as made:
        yield made


@pytest.fixture
def sam(loaded: tuple[Urls, Households]) -> Iterator[Ledger]:
    with ledger_app(*loaded, user="sam_user", role="adult") as made:
        yield made


def person(led: Ledger, name: str) -> str:
    [(found,)] = led.q(
        "SELECT id FROM person WHERE household_id = %s AND display_name LIKE %s",
        (led.hh.a, name + "%"),
    )
    return str(found)


def new(led: Ledger, **more: Any) -> str:
    spec = {"name": f"Jar {uuid.uuid4().hex[:6]}", "kind": "cash", "currency": "CAD"}
    return led.post("/v1/accounts", {**spec, **more}, 201)["id"]


def joint(alex: Ledger) -> str:
    owners = [{"person_id": person(alex, n), "share_bps": 5000} for n in ("Alex", "Sam")]
    return new(alex, owners=owners, visibility="shared")


def sharing(led: Ledger) -> dict[str, Any]:
    return {a["account_id"]: a for a in led.get("/v1/account-sharing")["accounts"]}


def set_level(led: Ledger, account: str, level: str, status: int = 200) -> Any:
    return led.send("PUT", f"/v1/accounts/{account}/sharing", {"visibility": level}, status)


def set_owners(led: Ledger, account: str, status: int = 200, **shares: int) -> Any:
    owners = [{"person_id": person(led, n), "share_bps": bps} for n, bps in shares.items()]
    return led.send("PUT", f"/v1/accounts/{account}/owners", {"owners": owners}, status)


def test_an_owner_sets_the_level_and_the_other_sees_it_or_not(alex: Ledger, sam: Ledger) -> None:
    account = new(sam)
    assert sam.get("/v1/account-sharing")["new_accounts"] == "private"
    assert sharing(sam)[account] == {
        "account_id": account, "visibility": "private", "mine": "private",
        "owners": [{"person_id": person(sam, "Sam"), "share_bps": 10_000, "signs_in": True}],
        "can_edit_owners": True,
    }  # fmt: skip
    assert account not in sharing(alex)
    done = set_level(sam, account, "balance_only")
    assert (done["visibility"], done["mine"]) == ("balance_only", "balance_only")
    seen = sharing(alex)[account]
    assert (seen["visibility"], seen["mine"], seen["can_edit_owners"]) == (
        "balance_only",
        None,
        False,
    )
    assert set_level(alex, account, "shared", 403)["code"] == "not_yours"
    assert set_owners(alex, account, 403, Alex=10_000)["code"] == "not_yours"


def test_a_hidden_account_answers_like_an_unknown_one(alex: Ledger, sam: Ledger) -> None:
    account, nowhere = new(sam), str(uuid.uuid4())
    for target in (account, nowhere):
        answers = [
            set_level(alex, target, "shared", 404),
            set_owners(alex, target, 404, Alex=10_000),
        ]
        assert answers == [{"code": "not_found", "message": "no such account"}] * 2


def test_the_strictest_choice_of_a_joint_account_applies(alex: Ledger, sam: Ledger) -> None:
    account = joint(alex)
    assert set_level(sam, account, "private")["visibility"] == "private"
    opened = set_level(alex, account, "shared")
    assert (opened["visibility"], opened["mine"]) == ("private", "shared")
    assert set_level(sam, account, "shared")["visibility"] == "shared"


def test_changing_who_sees_an_account_reloads_phones_and_reclassifies(
    alex: Ledger, sam: Ledger
) -> None:
    account = new(sam)
    page = alex.get("/v1/sync", schema=SYNC_SCHEMA)
    while page["has_more"]:
        page = alex.get("/v1/sync", schema=SYNC_SCHEMA, since=page["cursor"])
    alex.q("DELETE FROM procrastinate_jobs WHERE task_name = 'ledger:classify'")
    set_level(sam, account, "shared")
    assert alex.queued() == 1
    alex.get("/v1/sync", 410, schema=SYNC_SCHEMA, since=page["cursor"])


def test_owners_can_add_but_not_remove_someone_who_signs_in(alex: Ledger, sam: Ledger) -> None:
    account = new(sam)
    added = set_owners(sam, account, Sam=6000, Alex=4000)
    assert added["visibility"] == "private"
    assert sharing(alex)[account]["mine"] == "private"  # neither can open it alone
    refused = set_owners(sam, account, 409, Sam=10_000)
    assert "can remove" in refused["message"]
    # Leaving would hide it from Alex, or open it, without the other knowing.
    assert set_owners(alex, account, 409, Sam=10_000)["code"] == "conflict"
    set_level(sam, account, "shared")
    set_level(alex, account, "shared")
    left = set_owners(alex, account, Sam=10_000)
    assert (left["mine"], left["can_edit_owners"]) == (None, False)


def test_shares_must_add_up_and_name_members(sam: Ledger) -> None:
    account = new(sam)
    set_owners(sam, account, 422, Sam=9000)
    body = {"owners": [{"person_id": str(uuid.uuid4()), "share_bps": 10_000}]}
    sam.send("PUT", f"/v1/accounts/{account}/owners", body, 422)
    sam.send("PUT", f"/v1/accounts/{account}/owners", {"owners": []}, 422)


def test_a_childs_account_is_shared_and_anyone_who_manages_accounts_can_assign_it(
    loaded: tuple[Urls, Households], alex: Ledger
) -> None:
    account = new(alex, owners=[{"person_id": person(alex, "Maya"), "share_bps": 10_000}])
    found = sharing(alex)[account]
    assert (found["visibility"], found["mine"], found["can_edit_owners"]) == ("shared", None, True)
    assert set_level(alex, account, "private", 403)["code"] == "not_yours"
    with ledger_app(*loaded, user="sam_user", role="viewer") as viewer:
        assert sharing(viewer)[account]["can_edit_owners"] is False
        set_owners(viewer, account, 403, Sam=10_000)
    taken = set_owners(alex, account, Alex=5000, Maya=5000)
    assert (taken["visibility"], taken["mine"]) == ("shared", "shared")


def test_a_viewer_decides_about_their_own_accounts(
    loaded: tuple[Urls, Households], sam: Ledger
) -> None:
    account = new(sam)
    with ledger_app(*loaded, user="sam_user", role="viewer") as viewer:
        assert set_level(viewer, account, "shared")["visibility"] == "shared"


def test_it_is_recorded_without_telling_the_others(alex: Ledger, sam: Ledger) -> None:
    account = new(sam)
    key = {"Idempotency-Key": uuid.uuid4().hex}
    for _ in range(2):
        r = sam.client.put(f"/v1/accounts/{account}/sharing", json={"visibility": "private"},
                           headers=key)  # fmt: skip
        assert r.status_code == 200, r.text
    rows = sam.q("SELECT action, actor FROM audit_log WHERE target_id = %s "
                 "AND action = 'ledger.set_visibility'", (account,))  # fmt: skip
    assert rows == [("ledger.set_visibility", f"user:{uid('user', 'sam_user')}")]
    actions = [e["action"] for e in sam.get("/v1/edits")["edits"]]
    assert actions[0] == "set_visibility"
    assert "set_visibility" not in {
        e["action"] for e in alex.get("/v1/edits")["edits"][:1] if e["by"] == "Sam"
    }


def test_another_household_is_out_of_reach(loaded: tuple[Urls, Households], sam: Ledger) -> None:
    urls, hh = loaded
    account = new(sam)
    with ledger_app(urls, hh, household=hh.b, user="alex_user") as other:
        assert account not in sharing(other)
        set_level(other, account, "private", 404)


# ------------------------------------------------------------------ the console


@pytest.fixture
def w(loaded: tuple[Urls, Households]) -> Iterator[World]:
    with world(loaded[0]) as made:
        web_sign_in(made, "000000.rivera-alex.0001")
        yield made


def send(w: World, path: str, data: dict[str, str], status: int = 303) -> str:
    sent = {"csrf_token": csrf_token_for(w.client.cookies[CONSOLE_COOKIE]),
            "idempotency_key": uuid.uuid4().hex, **data}  # fmt: skip
    r = w.client.post(path, data=sent, headers=ORIGIN_HEADER, follow_redirects=False)
    assert r.status_code == status, r.text
    return r.text


def test_console_shows_and_changes_who_sees_an_account(w: World, alex: Ledger, sam: Ledger) -> None:
    mine, hidden = new(alex, name="Alex jar"), new(sam, name="Sam jar")
    listed = w.client.get("/console/sharing").text
    assert "Alex jar" in listed
    assert "Sam jar" not in listed
    path = f"/console/accounts/{mine}/sharing"
    assert "Who sees it" in w.client.get(path).text
    assert w.client.get(f"/console/accounts/{hidden}/sharing").status_code == 404

    send(w, path, {"visibility": "balance_only"})
    assert sharing(sam)[mine]["visibility"] == "balance_only"
    shares = {f"share_{person(alex, 'Alex')}": "66.67", f"share_{person(alex, 'Sam')}": "33.33"}
    send(w, f"/console/accounts/{mine}/owners", shares)
    assert [o["share_bps"] for o in sharing(sam)[mine]["owners"]] == [6667, 3333]
    for bad in ("66.667", "lots", "-5"):
        text = send(w, f"/console/accounts/{mine}/owners",
                    {**shares, f"share_{person(alex, 'Alex')}": bad}, 422)  # fmt: skip
        assert "percent" in text
    send(w, f"/console/accounts/{mine}/owners", {f"share_{person(alex, 'Alex')}": "100"}, 409)


def test_console_says_when_only_the_balance_is_shown(w: World, sam: Ledger) -> None:
    account = new(sam, visibility="balance_only")
    assert "Only its owners see the transactions" in w.client.get(
        f"/console/accounts/{account}"
    ).text  # fmt: skip
