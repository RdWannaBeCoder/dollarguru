"""The M1.8 console pages with a real console session, on Rivera (docs/specs/M1.8.md §3.8)."""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Iterator, Mapping
from datetime import date

import httpx
import pytest
from alembic import command

from dollarguru.entrypoints.http.console_ui.security import csrf_token_for
from dollarguru.entrypoints.http.wiring import CONSOLE_COOKIE
from integration.test_identity_console import ORIGIN_HEADER, web_sign_in
from support.db import Households, Urls, alembic_config
from support.identity_app import World, world
from support.ledger_app import Ledger, txn, uid
from support.privacy import open_accounts

LODGE = txn("t0302_lodge")


@pytest.fixture(scope="module")
def loaded(
    fresh_db_factory: Callable[[], Urls], household_loader: Callable[[Urls], Households]
) -> tuple[Urls, Households]:
    u = fresh_db_factory()
    command.upgrade(alembic_config(u.owner), "head")
    hh = household_loader(u)
    open_accounts(u, hh.a)
    return u, hh


@pytest.fixture
def w(loaded: tuple[Urls, Households]) -> Iterator[World]:
    with world(loaded[0]) as made:
        web_sign_in(made, "000000.rivera-alex.0001")
        yield made


@pytest.fixture
def led(loaded: tuple[Urls, Households], w: World) -> Ledger:
    ledger = Ledger(*loaded, w.client)
    ledger.reset()
    ledger.classify()
    return ledger


def page(w: World, path: str, status: int = 200) -> str:
    r = w.client.get(path)
    assert r.status_code == status, (path, r.text)
    assert r.headers["cache-control"] == "no-store"
    return r.text


def send(w: World, path: str, data: Mapping[str, object], status: int = 303) -> httpx.Response:
    sent = {
        "csrf_token": csrf_token_for(w.client.cookies[CONSOLE_COOKIE]),
        "idempotency_key": uuid.uuid4().hex,
        **data,
    }
    r = w.client.post(path, data=sent, headers=ORIGIN_HEADER, follow_redirects=False)
    assert r.status_code == status, r.text
    return r  # type: ignore[return-value]


def version(led: Ledger) -> dict[str, object]:
    [(n,)] = led.q("SELECT max(version) FROM txn_annotation WHERE txn_id = %s", (LODGE,))
    return {"version": n}


def test_every_page_renders(w: World, led: Ledger) -> None:
    text = page(w, "/console/transactions")
    assert "Older" in text
    older = re.search(r'href="(\?[^"]*before=[^"]*)"', text)
    assert older is not None
    assert "No transactions match" not in page(
        w, "/console/transactions" + older[1].replace("&amp;", "&")
    )
    found = page(w, "/console/transactions?q=lodge&view=all")
    assert "LAKESIDE LODGE" in found
    assert "SKYMAPLE" not in found
    assert "No transactions match" in page(w, "/console/transactions?q=nothing-like-this")
    page(w, "/console/transactions?before=junk", 422)
    detail = page(w, f"/console/transactions/{LODGE}")
    assert "The usual category for this merchant" in detail
    page(w, f"/console/transactions/{uuid.uuid4()}", 404)
    assert "grouped by merchant" in page(w, "/console/review")
    assert "No rules yet" in page(w, "/console/rules")
    assert "Nothing yet" in page(w, "/console/activity")
    assert "Known merchants" in page(w, "/console/categories")


def test_edit_split_note_and_undo(w: World, led: Ledger) -> None:
    path = f"/console/transactions/{LODGE}/edit"
    gifts, travel = led.category("gifts"), led.category("travel")
    send(w, path, {"what": "category", "category_id": gifts, "similar": "on", **version(led)})
    assert "Chosen by you" in page(w, f"/console/transactions/{LODGE}")
    split = {
        "what": "splits",
        "split_category": [gifts, travel, ""],
        "split_amount": ["-260.00", "-1000.00", ""],
        "split_memo": ["souvenirs", "", ""],
    }
    send(w, path, {**split, **version(led)})
    text = page(w, f"/console/transactions/{LODGE}")
    assert "souvenirs" in text
    wrong = {**split, "split_amount": ["-1.00", "-1.00", ""]}
    refused = send(w, path, {**wrong, **version(led)}, 422)
    assert "The splits must add up to -1260.00" in refused.text
    send(w, path, {"what": "notes", "note": "<b>us</b>", "tags": "a, b", "business": "on",
                   **version(led)})  # fmt: skip
    text = page(w, f"/console/transactions/{LODGE}")
    assert "&lt;b&gt;us&lt;/b&gt;" in text
    assert "business" in text
    assert "changed since you opened it" in send(
        w, path, {"what": "category", "category_id": gifts, "version": 1}, 409
    ).text  # fmt: skip

    activity = page(w, "/console/activity")
    undo = re.findall(r'action="(/console/activity/[^"]+/undo)"', activity)
    assert len(undo) >= 3
    send(w, undo[0], {})
    assert (
        "&lt;b&gt;us" not in re.split("<h3>History", page(w, f"/console/transactions/{LODGE}"))[0]
    )
    assert "undone" in page(w, "/console/activity")


def test_review_and_transfers(w: World, led: Ledger) -> None:
    rows = [led.add_row("maplecard_visa", -90_000, date(2026, 12, d), "ZZQ KIOSK") for d in (1, 2)]
    out = led.add_row("nb_chequing", -8_800, date(2026, 12, 2), "TRANSFER TO SAVINGS")
    for account in ("lc_savings", "nb_hisa"):
        led.add_row(account, 8_800, date(2026, 12, 2), "TRANSFER FROM CHEQUING")
    led.classify()
    text = page(w, "/console/review")
    assert text.count("This is the other side") == 2
    form = {"txn_id": rows, "category_id": led.category("gifts"), "always": "on"}
    send(w, "/console/review", form)
    assert "set Gifts" in page(w, "/console/rules")
    confirm = re.findall(r'action="(/console/transfers/[^"]+/confirm)"', text)
    back = f"/console/transactions/{out}"
    r = send(w, confirm[0], {"back": back})
    assert r.headers["location"] == back
    assert "Not a transfer" in page(w, back)
    unlink = confirm[0].replace("confirm", "unlink")
    assert (
        send(w, unlink, {"back": "https://evil.example"}).headers["location"] == "/console/review"
    )
    assert "choose a category" in send(
        w, "/console/review", {**form, "category_id": ""}, 422
    ).text.lower()  # fmt: skip


def test_rules_preview_create_order_and_switch(w: World, led: Ledger) -> None:
    link = re.search(r'href="(/console/rules\?[^"]+)"', page(w, f"/console/transactions/{LODGE}"))
    assert link is not None
    assert "Merchant is" in page(w, link[1].replace("&amp;", "&"))
    form: dict[str, object] = {
        "description": "lodge",
        "op": "contains",
        "min": "20",
        "direction": "out",
        "category_id": led.category("gifts"),
        "tags": "trip",
        "past": "on",
        "name": "Lodges",
    }
    seen = send(w, "/console/rules/preview", form, 200).text
    assert "Matches 1 past transactions and would change 1" in seen
    assert "No rules yet" in seen
    send(w, "/console/rules", form)
    send(w, "/console/rules", {**form, "name": "Second", "category_id": led.category("dining")})
    led.classify()
    assert "Dining" in page(w, f"/console/transactions/{LODGE}")
    ups = re.findall(r'action="(/console/rules/[^"]+/up)"', page(w, "/console/rules"))
    send(w, ups[0], {})
    text = page(w, "/console/rules")
    assert text.index("Lodges") < text.index("Second")
    off = re.findall(r'action="(/console/rules/[^"]+/disable)"', text)
    send(w, off[0], {})
    assert "Turn on" in page(w, "/console/rules")
    send(w, "/console/rules", {"name": "empty"}, 422)
    send(w, "/console/rules/preview", {"min": "x", "exclude": "on"}, 422)


def test_the_same_form_sent_twice_works_once(w: World, led: Ledger) -> None:
    form: dict[str, object] = {
        "name": "Boat",
        "group": "discretionary",
        "idempotency_key": "k" * 20,
    }
    send(w, "/console/categories", form)
    send(w, "/console/categories", form)
    text = page(w, "/console/categories")
    assert text.count('value="Boat"') == 1
    change = re.search(r'action="(/console/categories/[^"]+)"', text)
    assert change is not None
    send(w, change[1], {"hidden": "yes"})
    assert "Show" in page(w, "/console/categories")
    send(w, change[1], {"name": "Sailing"})
    assert "Sailing" in page(w, "/console/categories")


def test_correcting_a_manual_entry_keeps_its_category(w: World, led: Ledger) -> None:
    account = uid("account", "nb_chequing")
    form = {"posted_on": "2026-12-05", "amount": "-12.00", "description": "TEST LUNCH"}
    send(w, f"/console/accounts/{account}/transactions", form)
    [(first,)] = led.q("SELECT id FROM txn WHERE description_raw = 'TEST LUNCH'")
    led.classify()
    path = f"/console/transactions/{first}"
    edit = {"what": "category", "category_id": led.category("dining"), "version": 1}
    send(w, f"{path}/edit", edit)
    assert "Correct this entry" in page(w, path)
    fixed = {**form, "amount": "-13.50"}
    r = send(w, f"{path}/correct", fixed)
    text = page(w, r.headers["location"])
    assert "-13.50" in text
    assert "Chosen by you" in text
    send(w, f"{path}/correct", fixed, 422)
    # Its rows are removed here: `reset` cannot delete a replaced row.
    led.q("UPDATE txn SET superseded_by = NULL WHERE description_raw = 'TEST LUNCH'")


def test_writes_need_the_token_and_the_right_role(w: World, led: Ledger) -> None:
    path = f"/console/transactions/{LODGE}/edit"
    form = {"what": "category", "category_id": led.category("gifts"), "version": 1}
    assert w.client.post(path, data=form, headers=ORIGIN_HEADER).status_code == 403
    member = "UPDATE membership SET role = %s WHERE household_id = %s AND user_id = %s"
    who = (led.hh.a, uid("user", "alex_user"))
    partner = (led.hh.a, uid("user", "sam_user"))
    led.q(member, ("owner", *partner))  # a household always keeps one
    led.q(member, ("viewer", *who))
    try:
        text = page(w, f"/console/transactions/{LODGE}")
        assert "Change the category" not in text
        assert "Save" not in page(w, "/console/review")
        send(w, path, form, 403)
        send(w, f"/console/transactions/{LODGE}/correct", {}, 403)
    finally:
        led.q(member, ("owner", *who))
        led.q(member, ("adult", *partner))
