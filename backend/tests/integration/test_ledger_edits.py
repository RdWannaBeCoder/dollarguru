"""M1.8 part 2 over HTTP on Postgres 19: edits, splits, undo, transfers, rules, review, search
and own categories (docs/specs/M1.8.md §3.3 to §3.8, §9). Rivera household."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from datetime import date
from typing import Any

import pytest
from alembic import command

from support.db import Households, Urls, alembic_config, scoped
from support.ledger_app import Ledger, ledger_app, txn, uid
from support.privacy import open_accounts

LODGE, AIR, FITHUB = txn("t0302_lodge"), txn("t0214_air"), txn("t1110_fithub")
CEDARS = [txn(k) for k in ("t1107_cedar", "t1127_cedar", "t1209_cedar", "t1206_cedar")]


@pytest.fixture(scope="module")
def loaded(
    fresh_db_factory: Callable[[], Urls], household_loader: Callable[[Urls], Households]
) -> tuple[Urls, Households]:
    u = fresh_db_factory()
    command.upgrade(alembic_config(u.owner), "head")
    hh = household_loader(u)
    open_accounts(u, hh.a)
    return u, hh


@pytest.fixture(scope="module")
def shared(loaded: tuple[Urls, Households]) -> Iterator[Ledger]:
    with ledger_app(*loaded) as made:
        yield made


@pytest.fixture
def led(shared: Ledger) -> Ledger:
    """Every category decided by the engine alone, no edits, rules or suggestions."""
    shared.reset()
    shared.classify()
    return shared


def money(amount: str) -> dict[str, str]:
    return {"amount": amount, "currency": "CAD"}


def test_changing_the_plan_files_linked_contributions_again(led: Ledger) -> None:
    """M1.4 §2, item 2: an account Plaid or a statement gave no plan gets one by hand."""
    account = f"/v1/accounts/{uid('account', 'summit_resp')}"
    try:
        led.classify()
        november, december = txn("t1101_resp"), txn("t1201_resp")
        assert led.shown(november)[0] == "savings_resp"
        led.edit(december, category_id=led.category("dining"))
        before = len(led.events())
        out = led.send("PATCH", account, {"registered_plan": "FHSA"})
        assert out["registered_plan"] == "FHSA"
        [event] = led.events()[before:]
        assert (event["from"], event["to"]) == ("2026-11-01", "2026-12-01")
        led.classify()
        assert led.shown(november)[0] == "savings_fhsa"
        assert led.shown(december)[0] == "dining"  # a person's choice stays
        # No plan: the bank's wording still says RESP, so that is kept.
        cleared = led.send("PATCH", account, {"clear_registered_plan": True})
        assert cleared["registered_plan"] is None
        led.classify()
        assert led.shown(november)[0] == "savings_resp"
        # A nickname changes nothing about the transfers.
        before = len(led.events())
        led.send("PATCH", account, {"nickname": "Education"})
        assert len(led.events()) == before
        led.send("PATCH", account, {"registered_plan": "SAVINGS"}, 422)
        led.send("PATCH", account, {"registered_plan": "TFSA", "clear_registered_plan": True}, 422)
        chequing = f"/v1/accounts/{uid('account', 'nb_chequing')}"
        led.send("PATCH", chequing, {"registered_plan": "TFSA"}, 422)
        # Turning it into another kind of account takes the plan away.
        led.send("PATCH", account, {"registered_plan": "RESP"})
        assert led.send("PATCH", account, {"kind": "depository"})["registered_plan"] is None
    finally:
        body = {"kind": "investment", "registered_plan": "RESP", "clear_nickname": True}
        led.send("PATCH", account, body)


# ---------------------------------------------------------------------------------------- edits


def test_choosing_a_category_wins_for_good_and_is_logged_once(led: Ledger) -> None:
    assert led.shown(LODGE) == ("travel", "merchant", "spend")
    done = led.edit(LODGE, category_id=led.category("gifts"))
    after = done["transaction"]["transaction"]
    assert (after["category"]["key"], after["step"], after["version"]) == ("gifts", "person", 2)
    assert done["transaction"]["why"] == "Chosen by you"
    led.classify()
    assert led.shown(LODGE) == ("gifts", "person", "spend")

    [entry] = led.get("/v1/edits")["edits"]
    assert (entry["action"], entry["transactions"], entry["can_undo"]) == ("categorize", 1, True)
    assert entry["by"] == "Alex Rivera"
    [(action, meta)] = led.q(
        "SELECT action, meta FROM audit_log WHERE household_id = %s AND meta->>'edit_id' = %s",
        (led.hh.a, entry["id"]),
    )
    assert action == "ledger.categorize"
    assert "LODGE" not in str(meta)  # ids, codes and counts only

    versions = led.get(f"/v1/transactions/{LODGE}/history")["versions"]
    assert [(v["version"], v["by"]) for v in versions] == [(2, "Alex Rivera"), (1, None)]
    assert versions[1]["why"] == "The usual category for this merchant"


def test_a_stale_edit_is_refused(led: Ledger) -> None:
    led.edit(LODGE, note="first")
    r = led.edit(LODGE, 409, note="second", expected_version=1)
    assert r["code"] == "version_conflict"
    assert led.detail(LODGE)["transaction"]["note"] == "first"


def test_splits_must_add_up_and_drive_the_kind(led: Ledger) -> None:
    gifts, travel = led.category("gifts"), led.category("travel")
    bad = [{"category_id": gifts, "amount": money("-100.00")}]
    r = led.edit(LODGE, 422, splits=bad)
    assert "add up to -1260.00" in r["message"]
    euros = [{"category_id": gifts, "amount": {"amount": "-1260.00", "currency": "EUR"}}]
    assert "own currency" in led.edit(LODGE, 422, splits=euros)["message"]
    done = led.edit(
        LODGE,
        splits=[
            {"category_id": gifts, "amount": money("-260.00"), "memo": "souvenirs"},
            {"category_id": travel, "amount": money("-1000.00")},
        ],
        tags=[" cabin ", "shared"],
        note="long weekend",
        excluded=True,
        business=True,
    )
    detail = done["transaction"]
    assert [(s["category"]["key"], s["amount"]["amount"], s["memo"]) for s in detail["splits"]] == [
        ("gifts", "-260.00", "souvenirs"),
        ("travel", "-1000.00", None),
    ]
    t = detail["transaction"]
    assert (t["category"]["key"], t["split_count"], t["tags"]) == ("travel", 2, ["cabin", "shared"])
    assert (t["note"], t["excluded"], t["business"]) == ("long weekend", True, True)
    # The same content again says nothing new.
    assert led.edit(LODGE, note="long weekend")["edit_id"] is None
    assert led.edit(LODGE, 422)["message"] == "nothing to change"


@pytest.mark.parametrize(
    "change",
    [
        {"tags": ["x" * 41]},
        {"splits": []},
        {"category_id": str(uuid.uuid4())},
        {"splits": [{"category_id": str(uuid.uuid4()), "amount": money("0.00")}]},
    ],
)
def test_bad_edits_change_nothing(led: Ledger, change: dict[str, Any]) -> None:
    r = led.client.post(f"/v1/transactions/{LODGE}/edits", json={"expected_version": 1, **change})
    assert r.status_code in {404, 422}
    assert led.detail(LODGE)["transaction"]["version"] == 1


def test_a_refund_lowers_spending_and_income_counts_as_income(led: Ledger) -> None:
    back = led.add_row("maplecard_visa", 2_500, date(2026, 12, 3), "ZZQ RETURN")
    led.classify()
    assert led.shown(back) == ("uncategorized", "none", "income")
    led.edit(back, category_id=led.category("gifts"))
    assert led.shown(back) == ("gifts", "person", "refund")
    led.edit(back, category_id=led.category("salary"))
    assert led.shown(back) == ("salary", "person", "income")


# ----------------------------------------------------------------------------------- bulk, undo


def test_fifty_rows_are_one_line_in_the_log_and_one_undo(led: Ledger) -> None:
    rows = [
        led.add_row("maplecard_visa", -100 - n, date(2026, 11, 1), "ZZQ KIOSK 12")
        for n in range(50)
    ]
    led.classify()
    before = led.shown(rows[0])
    body = {"category_id": led.category("gifts"), "transaction_ids": rows}
    done = led.post("/v1/transactions/bulk-edits", body)
    assert (done["changed"], done["skipped"]) == (50, 0)
    assert len(led.get("/v1/edits")["edits"]) == 1
    assert all(led.shown(r)[0] == "gifts" for r in rows[:3])

    led.edit(rows[7], category_id=led.category("travel"))  # changed again since
    undone = led.post(f"/v1/edits/{done['edit_id']}/undo")
    assert (undone["changed"], undone["skipped"]) == (49, 1)
    led.classify()
    assert led.shown(rows[0]) == before
    assert led.shown(rows[7])[0] == "travel"
    assert led.post(f"/v1/edits/{done['edit_id']}/undo", status=409)["code"] == "conflict"
    assert led.post(f"/v1/edits/{undone['edit_id']}/undo", status=409)
    log = led.get("/v1/edits", limit=1)
    assert (log["edits"][0]["action"], log["edits"][0]["undoes"]) == ("undo", done["edit_id"])
    older = led.get("/v1/edits", before=log["next_before"], before_id=log["next_before_id"])
    assert [e["undone"] for e in older["edits"]] == [False, True]


def test_undo_restores_an_earlier_decision_with_its_splits(led: Ledger) -> None:
    gifts, travel = led.category("gifts"), led.category("travel")
    led.edit(
        LODGE,
        splits=[
            {"category_id": gifts, "amount": money("-260.00")},
            {"category_id": travel, "amount": money("-1000.00")},
        ],
        note="mine",
    )
    second = led.edit(LODGE, category_id=led.category("dining"), note="")
    led.post(f"/v1/edits/{second['edit_id']}/undo")
    d = led.detail(LODGE)
    assert [s["category"]["key"] for s in d["splits"]] == ["gifts", "travel"]
    assert (d["transaction"]["note"], d["transaction"]["step"]) == ("mine", "person")


def test_by_merchant_leaves_what_a_person_decided(led: Ledger) -> None:
    led.edit(CEDARS[0], category_id=led.category("gifts"))
    d = led.detail(CEDARS[1])
    assert d["similar_count"] == len(led.q(
        "SELECT 1 FROM txn_enrichment WHERE household_id = %s AND merchant_key = %s",
        (led.hh.a, d["transaction"]["merchant_key"]),
    )) - 2  # not itself, not the edited one  # fmt: skip
    body = {
        "category_id": led.category("groceries"),
        "merchant_key": d["transaction"]["merchant_key"],
    }
    assert led.post("/v1/transactions/bulk-edits", body)["changed"] == d["similar_count"] + 1
    assert led.shown(CEDARS[0])[0] == "gifts"
    assert led.shown(CEDARS[1])[0] == "groceries"
    assert led.post("/v1/transactions/bulk-edits", {"category_id": body["category_id"]}, 422)


def test_a_retry_with_the_same_key_writes_once(led: Ledger) -> None:
    body = {"expected_version": 1, "note": "once"}
    path, headers = f"/v1/transactions/{LODGE}/edits", {"Idempotency-Key": f"k-{uuid.uuid4()}"}
    first = led.client.post(path, json=body, headers=headers)
    again = led.client.post(path, json=body, headers=headers)
    assert first.json() == again.json()
    assert led.detail(LODGE)["transaction"]["version"] == 2


# ------------------------------------------------------------------------------------ transfers


def test_link_unlink_and_undo(led: Ledger) -> None:
    out = led.add_row("nb_chequing", -7_777, date(2026, 12, 2), "ZZQ AAA")
    inn = led.add_row("lc_savings", 7_777, date(2026, 12, 9), "ZZQ BBB")
    led.classify()
    assert led.shown(out)[1] == "none"
    body = {"out_transaction_id": out, "in_transaction_id": inn}
    made = led.post("/v1/transfers", body, 201)
    assert led.shown(out) == ("transfer", "transfer", "transfer")
    [side] = led.detail(out)["transfers"]
    assert (side["status"], side["by_hand"], side["other"]["id"]) == ("linked", True, inn)
    led.classify()
    assert led.shown(inn) == ("transfer", "transfer", "transfer")
    # A note on a linked row leaves it a transfer.
    led.edit(out, note="for the roof")
    assert led.shown(out)[1] == "transfer"
    assert led.post("/v1/transfers", body, 409)

    gone = led.post(f"/v1/transfers/{made['transfer_id']}/unlink")
    led.classify()
    assert led.shown(out)[:2] == ("uncategorized", "none")
    assert led.detail(out)["transaction"]["note"] == "for the roof"
    assert led.detail(out)["transfers"] == []
    led.post(f"/v1/edits/{gone['edit_id']}/undo")
    led.classify()
    assert led.shown(out)[1] == "transfer"
    # And linking a pair once rejected works too.
    led.post(f"/v1/transfers/{made['transfer_id']}/unlink")
    led.post("/v1/transfers", body, 201)
    assert led.shown(inn)[1] == "transfer"


def test_undoing_a_link_made_by_hand(led: Ledger) -> None:
    out = led.add_row("nb_chequing", -7_778, date(2026, 12, 2), "ZZQ AAA")
    inn = led.add_row("lc_savings", 7_778, date(2026, 12, 9), "ZZQ BBB")
    led.classify()
    made = led.post("/v1/transfers", {"out_transaction_id": out, "in_transaction_id": inn}, 201)
    led.post(f"/v1/edits/{made['edit_id']}/undo")
    led.classify()
    assert led.shown(out)[:2] == ("uncategorized", "none")
    assert led.detail(out)["transfers"] == []


@pytest.mark.parametrize(
    ("out_account", "out_amount", "in_amount"),
    [("lc_savings", -5_000, 5_000), ("nb_chequing", -5_000, 5_001), ("nb_chequing", 5_000, 5_000)],
)
def test_impossible_transfers_are_refused(
    led: Ledger, out_account: str, out_amount: int, in_amount: int
) -> None:
    out = led.add_row(out_account, out_amount, date(2026, 12, 2), "ZZQ AAA")
    inn = led.add_row("lc_savings", in_amount, date(2026, 12, 2), "ZZQ BBB")
    led.post("/v1/transfers", {"out_transaction_id": out, "in_transaction_id": inn}, 422)


def test_an_ordinary_category_takes_a_transfer_apart(led: Ledger) -> None:
    out, inn = txn("t1116_to_hisa"), None
    [side] = led.detail(out)["transfers"]
    inn = side["other"]["id"]
    done = led.edit(out, category_id=led.category("gifts"))
    led.classify()
    assert led.shown(out) == ("gifts", "person", "spend")
    assert led.detail(inn)["transfers"] == []
    led.post(f"/v1/edits/{done['edit_id']}/undo")
    led.classify()
    assert led.shown(out)[1] == "transfer"
    assert led.detail(inn)["transfers"][0]["other"]["id"] == out


def test_an_ambiguous_transfer_waits_in_review(led: Ledger) -> None:
    out = led.add_row("nb_chequing", -8_800, date(2026, 12, 2), "TRANSFER TO SAVINGS")
    first = led.add_row("lc_savings", 8_800, date(2026, 12, 2), "TRANSFER FROM CHEQUING")
    second = led.add_row("nb_hisa", 8_800, date(2026, 12, 2), "TRANSFER FROM CHEQUING")
    led.classify()
    [card] = [c for c in led.get("/v1/review")["cards"] if c["kind"] == "transfer"]
    assert card["transaction_ids"] == [out]
    candidates = {c["other"]["id"]: c["transfer_id"] for c in card["candidates"]}
    assert set(candidates) == {first, second}
    led.post(f"/v1/transfers/{candidates[first]}/confirm")
    led.classify()
    assert led.detail(out)["transfers"][0]["other"]["id"] == first
    assert led.detail(second)["transfers"] == []
    assert led.post(f"/v1/transfers/{candidates[second]}/confirm", status=404)


# ---------------------------------------------------------------------------------------- rules


def rule(led: Ledger, category: str, **conditions: Any) -> dict[str, Any]:
    return {"conditions": conditions, "actions": {"category_id": led.category(category)}}


def test_two_separate_corrections_propose_a_rule(led: Ledger) -> None:
    dining = led.category("groceries")
    led.edit(CEDARS[0], category_id=dining)
    assert led.get("/v1/rules")["rules"] == []
    led.edit(CEDARS[1], category_id=dining)
    [proposed] = led.get("/v1/rules")["rules"]
    assert (proposed["status"], proposed["origin"]) == ("proposed", "learned")
    assert proposed["summary"].startswith("When merchant is ")
    led.classify()
    assert led.shown(CEDARS[2])[0] == "dining"  # a proposal does nothing

    # A different answer takes it back.
    changed = led.edit(CEDARS[2], category_id=led.category("gifts"))
    assert led.get("/v1/rules")["rules"] == []
    led.edit(CEDARS[2], category_id=dining)
    assert changed["edit_id"]
    [proposed] = led.get("/v1/rules")["rules"]

    led.send("PATCH", f"/v1/rules/{proposed['id']}", {"status": "active", "apply_to_past": True})
    assert led.queued() == 1
    led.classify()
    assert led.shown(CEDARS[3])[:2] == ("groceries", "rule")
    assert led.detail(CEDARS[3])["why"].startswith("Your rule. When merchant is")


def test_one_bulk_action_is_one_correction_and_a_dismissal_lasts(led: Ledger) -> None:
    body = {"category_id": led.category("groceries"), "transaction_ids": CEDARS[:3]}
    led.post("/v1/transactions/bulk-edits", body)
    assert led.get("/v1/rules")["rules"] == []
    led.edit(CEDARS[3], category_id=led.category("groceries"))
    [proposed] = led.get("/v1/rules")["rules"]
    led.send("PATCH", f"/v1/rules/{proposed['id']}", {"status": "dismissed"})
    extra = led.add_row("maplecard_visa", -1_000, date(2026, 12, 8), "CEDAR BISTRO OTTAWA")
    led.classify()
    led.edit(extra, category_id=led.category("groceries"))
    assert led.get("/v1/rules")["rules"] == []


def test_a_new_rule_starts_now_unless_asked_for_the_past(led: Ledger) -> None:
    old = led.add_row("maplecard_visa", -1_000, date(2026, 12, 1), "ZZQ KIOSK")
    led.classify()
    made = led.post(
        "/v1/rules", rule(led, "gifts", description={"op": "contains", "value": "zzq"}), 201
    )
    assert made["applies_since"]
    new = led.add_row("maplecard_visa", -1_000, date(2026, 12, 1), "ZZQ KIOSK")
    led.classify()
    assert (led.shown(old)[1], led.shown(new)[:2]) == ("none", ("gifts", "rule"))
    led.send("PATCH", f"/v1/rules/{made['id']}", {"apply_to_past": True})
    led.classify()
    assert led.shown(old)[:2] == ("gifts", "rule")
    [shown] = led.get("/v1/rules")["rules"]
    assert (shown["applies_since"], shown["hits"] >= 2) == (None, True)
    led.send("PATCH", f"/v1/rules/{made['id']}", {"status": "disabled", "name": "Kiosk"})
    led.classify()
    assert led.shown(old)[1] == "none"


def test_order_decides_and_preview_writes_nothing(led: Ledger) -> None:
    row = led.add_row("maplecard_visa", -1_000, date(2026, 12, 1), "ZZQ KIOSK")
    mine = led.add_row("maplecard_visa", -2_000, date(2026, 12, 1), "ZZQ KIOSK")
    led.classify()
    led.edit(mine, category_id=led.category("travel"))
    match = {"op": "starts_with", "value": "test zzq"}
    seen = led.post(
        "/v1/rules/preview",
        rule(led, "gifts", description=match, amount={"min": "5.00"}, direction="out"),
    )
    assert (seen["matches"], seen["changes"], seen["decided_by_you"]) == (2, 1, 1)
    assert led.get("/v1/rules")["rules"] == []

    first = led.post(
        "/v1/rules", {**rule(led, "gifts", description=match), "apply_to_past": True}, 201
    )
    second = led.post(
        "/v1/rules", {**rule(led, "dining", description=match), "apply_to_past": True}, 201
    )
    led.classify()
    assert led.shown(row)[0] == "dining"  # the newest is tried first
    led.send("PUT", "/v1/rules/order", {"rule_ids": [first["id"], second["id"]]})
    led.classify()
    assert led.shown(row)[0] == "gifts"
    assert led.shown(mine)[:2] == ("travel", "person")
    assert led.send("PUT", "/v1/rules/order", {"rule_ids": [first["id"]]}, 409)


@pytest.mark.parametrize(
    "body",
    [
        {"conditions": {}, "actions": {"exclude": True}},
        {"conditions": {"direction": "in"}, "actions": {}},
        {"conditions": {"account_ids": [str(uuid.uuid4())]}, "actions": {"exclude": True}},
        {"conditions": {"amount": {"min": "9", "max": "1"}}, "actions": {"exclude": True}},
        {
            "conditions": {"description": {"op": "equals", "value": "*"}},
            "actions": {"exclude": True},
        },
    ],
)
def test_unusable_rules_are_refused(led: Ledger, body: dict[str, Any]) -> None:
    led.post("/v1/rules", body, 422)
    led.post("/v1/rules/preview", body, 422)


# --------------------------------------------------------------------------------------- review


def test_review_groups_by_merchant_and_always_makes_the_rule(led: Ledger) -> None:
    rows = [
        led.add_row("maplecard_visa", -500_000 - n, date(2026, 12, n), "ZZQ KIOSK")
        for n in (1, 2, 3)
    ]
    led.classify()
    queue = led.get("/v1/review")
    card = queue["cards"][0]
    assert (card["kind"], card["count"], card["total"]["amount"]) == (
        "uncategorized", 3, "-15000.06",
    )  # fmt: skip
    assert set(card["transaction_ids"]) == set(rows)
    assert queue["transaction_count"] == sum(c["count"] for c in queue["cards"])
    body = {
        "transaction_ids": card["transaction_ids"],
        "category_id": led.category("gifts"),
        "always": True,
    }
    done = led.post("/v1/review/decisions", body)
    assert done["changed"] == 3
    [made] = led.get("/v1/rules")["rules"]
    assert (made["id"], made["status"], made["origin"]) == (done["rule_id"], "active", "user")
    new = led.add_row("maplecard_visa", -900, date(2026, 12, 11), "ZZQ KIOSK")
    led.classify()
    assert led.shown(new)[:2] == ("gifts", "rule")
    ids = [i for c in led.get("/v1/review")["cards"] for i in c["transaction_ids"]]
    assert not set(ids) & {*rows, new}


# --------------------------------------------------------------------------------------- search


def test_search_filters_and_pages(led: Ledger) -> None:
    pending = led.add_row("maplecard_visa", -1_111, None, "ZZQ KIOSK")
    led.classify()
    led.edit(LODGE, note="Family trip", tags=["cabin"])

    def ids(**params: Any) -> list[str]:
        return [t["id"] for t in led.get("/v1/transactions", limit=200, **params)["transactions"]]

    everything = ids()
    # Rows without a date yet come first; among themselves they are ordered by id.
    undated = {
        str(i)
        for (i,) in led.q(
            "SELECT id FROM txn_current WHERE household_id = %s AND posted_on IS NULL", (led.hh.a,)
        )
    }
    assert pending in undated
    assert set(everything[: len(undated)]) == undated
    assert len(everything) == led.q(
        "SELECT count(*) FROM txn_current WHERE household_id = %s", (led.hh.a,)
    )[0][0]  # fmt: skip
    paged: list[str] = []
    cursor: str | None = None
    while True:
        params: dict[str, Any] = {"before": cursor} if cursor else {}
        page = led.get("/v1/transactions", limit=37, **params)
        paged += [t["id"] for t in page["transactions"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert paged == everything

    assert (
        ids(q="lodge") == ids(q="family TRIP") == ids(q="1,260.00") == ids(tag="cabin") == [LODGE]
    )
    assert ids(q="100%") == []
    assert set(ids(q="cedar bistro")) >= set(CEDARS)
    assert LODGE in ids(category_id=led.category("travel"), first_day="2026-03-01",
                        last_day="2026-03-31")  # fmt: skip
    assert ids(amount_min="1260", amount_max="1260.00", direction="out") == [LODGE]
    assert ids(amount_min="1260", amount_max="1260.00", direction="in") == []
    assert set(ids(account_id=str(uid("account", "lc_savings")))) <= set(everything)
    assert txn("t1101_payroll") in ids(view="income")
    assert txn("t1116_to_hisa") in ids(view="transfers")
    assert pending in ids(view="review")
    key = led.detail(CEDARS[0])["transaction"]["merchant_key"]
    assert set(ids(merchant_key=key)) >= set(CEDARS)
    led.get("/v1/transactions", 422, before="nonsense")
    led.get("/v1/transactions", 422, first_day="2026-02-01", last_day="2026-01-01")
    led.get(f"/v1/transactions/{uuid.uuid4()}", 404)
    led.get(f"/v1/transactions/{uuid.uuid4()}/history", 404)

    [hit] = led.get("/v1/merchants", q="cedar bis")["merchants"]
    assert (hit["key"], hit["count"] >= 4) == (key, True)
    assert led.get("/v1/merchants", q="a", limit=5)["merchants"]


# ------------------------------------------------------------------------- own categories, access


def test_own_categories_have_two_levels_and_hide(led: Ledger) -> None:
    travel = led.category("travel")
    top = led.post("/v1/categories", {"name": " Boat ", "group": "discretionary"}, 201)
    assert top["name"] == "Boat"
    fuel = led.post("/v1/categories", {"name": "Fuel", "parent_id": top["id"]}, 201)
    assert (fuel["group"], fuel["parent_id"]) == ("discretionary", top["id"])
    led.post("/v1/categories", {"name": "Deep", "parent_id": fuel["id"]}, 422)
    led.post("/v1/categories", {"name": "boat", "group": "essential"}, 409)
    led.post("/v1/categories", {"name": "No group"}, 422)
    led.send("PATCH", f"/v1/categories/{travel}", {"name": "Trips"}, 409)

    led.edit(LODGE, category_id=fuel["id"])
    assert led.shown(LODGE) == ("Fuel", "person", "spend")
    found = led.get("/v1/transactions", category_id=top["id"])["transactions"]
    assert [t["id"] for t in found] == [LODGE]  # a parent includes what is under it
    led.send("PATCH", f"/v1/categories/{top['id']}", {"hidden": True}, 409)
    hidden = led.send("PATCH", f"/v1/categories/{fuel['id']}", {"hidden": True, "name": "Gas"})
    assert (hidden["hidden"], hidden["name"]) == (True, "Gas")
    assert led.shown(LODGE)[0] == "Gas"
    led.edit(AIR, 422, category_id=fuel["id"])
    # A rule can use one of your own.
    led.send("PATCH", f"/v1/categories/{fuel['id']}", {"hidden": False})
    body = {
        "conditions": {"description": {"op": "contains", "value": "skymaple"}},
        "actions": {"category_id": fuel["id"]},
        "apply_to_past": True,
    }
    led.post("/v1/rules", body, 201)
    led.classify()
    assert led.shown(AIR)[:2] == ("Gas", "rule")


def test_a_viewer_reads_but_cannot_write(loaded: tuple[Urls, Households], led: Ledger) -> None:
    gifts = led.category("gifts")
    writes: list[tuple[str, str, Any]] = [
        ("POST", f"/v1/transactions/{LODGE}/edits", {"expected_version": 1, "category_id": gifts}),
        ("POST", "/v1/transactions/bulk-edits", {"category_id": gifts, "transaction_ids": [LODGE]}),
        ("POST", "/v1/review/decisions", {"category_id": gifts, "transaction_ids": [LODGE]}),
        ("POST", "/v1/transfers", {"out_transaction_id": LODGE, "in_transaction_id": AIR}),
        ("POST", "/v1/categories", {"name": "Mine", "group": "essential"}),
        ("POST", "/v1/rules", rule(led, "gifts", direction="out")),
        ("PUT", "/v1/rules/order", {"rule_ids": []}),
        ("POST", f"/v1/edits/{uuid.uuid4()}/undo", None),
        ("PUT", f"/v1/accounts/{uid('account', 'nb_hisa')}/ai-exclusion", {"excluded": True}),
    ]
    with ledger_app(*loaded, role="viewer") as viewer:
        viewer.get("/v1/transactions")
        viewer.get("/v1/review")
        for method, path, body in writes:
            assert viewer.send(method, path, body, 403)["code"] == "permission_denied"


def test_another_household_sees_and_changes_nothing(
    loaded: tuple[Urls, Households], led: Ledger
) -> None:
    urls, hh = loaded
    own = led.post("/v1/categories", {"name": "Boat", "group": "discretionary"}, 201)
    made = led.post("/v1/rules", rule(led, "gifts", direction="out"), 201)
    done = led.edit(LODGE, category_id=own["id"])
    with ledger_app(urls, hh, household=hh.b) as other:
        other.get(f"/v1/transactions/{LODGE}", 404)
        other.get(f"/v1/transactions/{LODGE}/history", 404)
        other.edit(LODGE, 404, note="x", expected_version=2)
        other.post(f"/v1/edits/{done['edit_id']}/undo", status=404)
        other.send("PATCH", f"/v1/rules/{made['id']}", {"status": "disabled"}, 404)
        other.send("PATCH", f"/v1/categories/{own['id']}", {"name": "x"}, 404)
        path = f"/v1/accounts/{uid('account', 'nb_hisa')}/ai-exclusion"
        other.send("PUT", path, {"excluded": True}, 404)
        led.send("PUT", path, {"excluded": True})
        assert other.get("/v1/ai-exclusions") == {"account_ids": []}
        assert done["edit_id"] not in {e["id"] for e in other.get("/v1/edits")["edits"]}
        assert made["id"] not in {r["id"] for r in other.get("/v1/rules")["rules"]}
        ids = {t["id"] for t in other.get("/v1/transactions", limit=200)["transactions"]}
        assert LODGE not in ids
        # Even an id guessed right cannot be used as a category.
        mine = next(iter(ids))
        version = other.detail(mine)["transaction"]["version"]
        other.edit(mine, 404, category_id=own["id"], expected_version=version)
    with scoped(urls.app, hh.b) as conn:
        for table in ("rule", "ledger_edit", "category_suggestion"):
            sql = f"SELECT count(*) FROM {table} WHERE household_id = %s"
            assert conn.execute(sql, (hh.a,)).fetchone() == (0,)  # type: ignore[arg-type]
