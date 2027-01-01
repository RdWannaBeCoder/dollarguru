"""The budget pages with a real console session, on Rivera (docs/specs/M1.9.md §7)."""

from __future__ import annotations

import html
import re
import uuid
from collections.abc import Iterator

import pytest

from integration.test_ledger_console import loaded, page, send, w
from support.db import Households, Urls
from support.identity_app import World
from support.ledger_app import Ledger, txn, uid

__all__ = ["loaded", "w"]  # the fixtures

LODGE = txn("t0302_lodge")


@pytest.fixture
def led(loaded: tuple[Urls, Households], w: World) -> Iterator[Ledger]:
    made = Ledger(*loaded, w.client)
    made.q("DELETE FROM budget")
    yield made
    made.q("DELETE FROM budget")


def form(led: Ledger, **more: object) -> dict[str, object]:
    return {
        "name": "Trips",
        "period_type": "annual",
        "start_on": "2026-01-01",
        "total": "12000.00",
        "slots": 2,
        "categories_0": [led.category("travel")],
        "planned_0": "9000.00",
        "rollover_0": "unused",
        "cap_0": "100.00",
        "thresholds": "75, 100",
        "rest_rollover": "none",
        **more,
    }


def create(w: World, led: Ledger, **more: object) -> str:
    send(w, "/console/budgets", form(led, **more))
    [(found,)] = led.q("SELECT id FROM budget ORDER BY created_at DESC LIMIT 1")
    return f"/console/budgets/{found}"


def test_create_change_and_settings(w: World, led: Ledger) -> None:
    assert "No budgets yet" in page(w, "/console/budgets")
    path = create(w, led, on_home="on")
    assert "Trips" in page(w, "/console/budgets")
    text = page(w, path + "?on=2026-06-01")
    assert "8,940.00" in text or "8940.00" in text
    assert "Everything else" in text
    assert "Past periods" in text
    [line] = re.findall(r'name="line_0" value="([^"]+)"', text)
    assert 'value="9000.00"' in text
    assert 'value="75, 100"' in text
    on_line = page(w, f"{path}?on=2026-06-01&line={line}")
    assert "LAKESIDE LODGE" in on_line or "Lakeside Lodge" in on_line
    assert "on this line" in on_line
    page(w, f"{path}?on=2026-06-01&line=rest")
    assert w.client.get(f"{path}?line={'-' * 36}").status_code == 422
    page(w, f"{path}?on=2020-01-01", 404)
    page(w, f"/console/budgets/{uuid.uuid4()}", 404)

    change = form(led, line_0=line, planned_0="9500.00", version=1, applies="from_this_period")
    send(w, f"{path}/plan", change)
    assert 'value="9500.00"' in page(w, path)
    assert "changed" in html.unescape(send(w, f"{path}/plan", change, 409).text)
    emptied = form(led, planned_0="", version=2, applies="from_this_period")
    send(w, f"{path}/plan", emptied)
    assert "Everything else</td>" in page(w, path)
    assert 'name="line_0"' not in page(w, path)

    send(w, f"{path}/settings", {"name": "Old trips", "archived": "on"})
    assert "Old trips" not in page(w, "/console/budgets")
    assert "Old trips (archived)" in page(w, "/console/budgets?archived=true")
    assert "Change the plan" not in page(w, path)


def test_mistakes_are_explained(w: World, led: Ledger) -> None:
    for wrong in (
        {"total": "abc"},
        {"start_on": ""},
        {"start_on": "soon"},
        {"period_type": "daily"},
        {"thresholds": "lots"},
        {"rollover_0": "sometimes"},
        {"categories_0": ["junk"]},
        {"accounts": ["junk"]},
        {"period_type": "event"},
        {"planned_0": "13000.00"},
    ):
        text = send(w, "/console/budgets", form(led, **wrong), 422).text
        assert "/console/budgets" in text
    assert led.q("SELECT count(*) FROM budget") == [(0,)]


def test_the_transaction_page_says_what_it_counts_in(w: World, led: Ledger) -> None:
    path = create(w, led)
    shown = f"/console/transactions/{LODGE}"
    assert "Counts in" in page(w, shown)
    assert "Take out" in page(w, shown)
    send(w, f"{path}/picks/{LODGE}/remove", {})
    text = page(w, shown)
    assert "Not in this budget" in text
    assert "chosen by hand" in text
    send(w, f"{path}/picks/{LODGE}/add", {"count_on": ""})
    assert "Take out" in page(w, shown)
    send(w, f"{path}/picks/{LODGE}/reset", {})
    assert "chosen by hand" not in page(w, shown)
    send(w, f"{path}/picks/{LODGE}/explode", {}, 404)


def test_viewers_only_look(w: World, led: Ledger) -> None:
    path = create(w, led)
    member = "UPDATE membership SET role = %s WHERE household_id = %s AND user_id = %s"
    who = (led.hh.a, uid("user", "alex_user"))
    partner = (led.hh.a, uid("user", "sam_user"))
    led.q(member, ("owner", *partner))  # a household always keeps one
    led.q(member, ("viewer", *who))
    try:
        assert "New budget" not in page(w, "/console/budgets")
        assert "Change the plan" not in page(w, path)
        assert "Take out" not in page(w, f"/console/transactions/{LODGE}")
        send(w, f"{path}/settings", {"name": "x"}, 403)
    finally:
        led.q(member, ("owner", *who))
        led.q(member, ("adult", *partner))
