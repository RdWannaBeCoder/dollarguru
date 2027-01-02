"""What a second person sees of Sam's private account over the API (docs/specs/M1.12.md §3.3)."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from typing import Any

import pytest
from alembic import command

from dollarguru.contexts.platform.domain.sync import SYNC_SCHEMA
from dollarguru.entrypoints.http.console_ui.security import csrf_token_for
from dollarguru.entrypoints.http.wiring import CONSOLE_COOKIE
from integration.test_identity_console import ORIGIN_HEADER, web_sign_in
from support.db import Households, Urls, alembic_config
from support.identity_app import world
from support.ledger_app import Ledger, ledger_app
from support.privacy import PrivateAccount, fill_private_account, set_level


@dataclass
class Two:
    urls: Urls
    private: PrivateAccount
    alex: Ledger
    sam: Ledger
    hh: uuid.UUID

    def level(self, level: str) -> None:
        set_level(self.urls, self.hh, self.private.sam, self.private.account, level)


@pytest.fixture(scope="module")
def made(
    fresh_db_factory: Callable[[], Urls], household_loader: Callable[[Urls], Households]
) -> tuple[Urls, Households, PrivateAccount]:
    urls = fresh_db_factory()
    command.upgrade(alembic_config(urls.owner), "head")
    hh = household_loader(urls)
    return urls, hh, fill_private_account(urls.admin, hh.a)


@pytest.fixture
def two(made: tuple[Urls, Households, PrivateAccount]) -> Iterator[Two]:
    urls, hh, private = made
    with ledger_app(urls, hh) as alex, ledger_app(urls, hh, user="sam_user", role="adult") as sam:
        both = Two(urls, private, alex, sam, hh.a)
        both.level("private")
        yield both


# ------------------------------------------------------------------ bank logins


def test_only_the_person_whose_login_it_is_can_manage_it(two: Two) -> None:
    two.level("balance_only")
    path = f"/v1/connections/{two.private.connection}"
    two.alex.get(path)  # the bank and its status are no secret here
    suggestion = str(
        two.alex.q("SELECT id FROM link_suggestion WHERE external_account_id = 'x'")[0][0]
    )
    for method, url, body in (
        ("POST", f"{path}/repair", None),
        ("POST", f"{path}/disconnect", None),
        ("POST", f"/v1/link-suggestions/{suggestion}/dismiss", None),
    ):
        r = two.alex.client.request(method, url, json=body)
        assert r.status_code == 403, (url, r.text)
        assert r.json()["code"] == "not_yours"
    two.sam.post(f"{path}/repair")


def test_sync_counts_of_a_login_stay_with_its_person(two: Two) -> None:
    two.level("balance_only")
    two.alex.q("UPDATE sync_run SET counts = '{\"txns_new\": 7}' WHERE connection_id = %s",
               (two.private.connection,))  # fmt: skip
    path = f"/v1/connections/{two.private.connection}"
    assert two.alex.get(path)["runs"][0]["counts"] == {}
    assert two.sam.get(path)["runs"][0]["counts"] == {"txns_new": 7}

    def runs(who: Ledger) -> list[Any]:
        found, _ = drain(who)
        return [r["counts"] for r in found["changes"]["sync_run"]
                if r["connection_id"] == str(two.private.connection)]  # fmt: skip

    assert runs(two.alex) == [{}]
    assert runs(two.sam) == [{"txns_new": 7}]


# ------------------------------------------------------------------ transfers

NOT_SEEN = "in an account you can't see"


def _transfer(two: Two, amount: int, out_of: str = "nb_chequing") -> tuple[str, str]:
    """Money from one of Alex's accounts into Sam's private savings, found by the classifier."""
    day = date(2026, 12, 5)
    out = two.alex.add_row(out_of, -amount, day, "TRANSFER TO SAVINGS")
    inn = two.alex.add_row("lc_savings", amount, day, "TRANSFER FROM CHEQUING")
    two.alex.classify()
    return out, inn


def test_a_transfer_to_a_private_account_says_so_and_stays_one(two: Two) -> None:
    out, inn = _transfer(two, 77123)
    mine = two.alex.detail(out)
    assert mine["transaction"]["kind"] == "transfer"
    assert mine["transaction"]["transfer_id"] is None
    assert mine["transfers"] == []
    assert NOT_SEEN in mine["why"]
    assert two.sam.detail(out)["transfers"][0]["other"]["id"] == inn
    version = mine["transaction"]["version"]

    groceries = {"category_id": two.alex.category("groceries")}
    refused = two.alex.edit(out, 409, expected_version=version, **groceries)
    assert NOT_SEEN in refused["message"]
    r = two.alex.post("/v1/transactions/bulk-edits", {"transaction_ids": [out], **groceries}, 409)
    assert NOT_SEEN in r["message"]
    other = two.alex.add_row("nb_hisa", 77123, date(2026, 12, 5), "DEPOSIT")
    two.alex.post("/v1/transfers", {"out_transaction_id": out, "in_transaction_id": other}, 409)
    two.alex.edit(out, expected_version=version, note="for the trip")  # a note is fine
    assert two.sam.detail(out)["transfers"][0]["other"]["id"] == inn


def test_the_category_of_a_transfer_does_not_tell_what_the_hidden_account_is(two: Two) -> None:
    day = date(2026, 12, 6)
    out = two.alex.add_row("nb_chequing", -88123, day, "TRANSFER")
    two.alex.add_row("lc_tfsa", 88123, day, "TRANSFER")
    two.alex.classify()
    assert two.alex.shown(out)[0] == "transfer"


def test_a_possible_transfer_nobody_sees_both_sides_of_is_not_suggested(two: Two) -> None:
    alex = two.alex
    jar, day = alex.private_account("Alex jar"), date(2026, 12, 7)
    both = (two.private.account, two.sam.private_account("Sam jar"))

    def suggested(row: str) -> int:
        return len(alex.q("SELECT 1 FROM transfer_link WHERE status = 'suggested' "
                          "AND out_txn_id = %s", (row,)))  # fmt: skip

    for n, side in enumerate(
        ("nb_chequing", jar)
    ):  # two possible partners each, so nothing links by itself
        out = alex.add_row(side, -99123 - n, day, "TRANSFER")
        for account in both:
            alex.add_row(account, 99123 + n, day, "TRANSFER")
        alex.classify()
        # Sam sees both sides of the first and can answer; nobody does of the second.
        assert suggested(out) == (0 if side == jar else 2)


# ------------------------------------------------------------------ rules


def _purchases(two: Two, account: Any, shop: str, n: int = 2) -> list[str]:
    rows = [two.alex.add_row(account, -1100 - i, date(2026, 12, 8), shop) for i in range(n)]
    two.alex.classify()
    return rows


def _rules(who: Ledger) -> list[str]:
    return [r["summary"] for r in who.get("/v1/rules")["rules"]]


def test_corrections_in_a_private_account_teach_a_rule_of_ones_own(two: Two) -> None:
    hobby = two.sam.category("hobbies")
    for t in _purchases(two, "lc_savings", "QUIET YARN"):
        two.sam.edit(t, category_id=hobby)
    [mine] = [r for r in two.sam.get("/v1/rules")["rules"] if "YARN" in r["summary"].upper()]
    assert mine["status"] == "proposed"
    assert mine["summary"].startswith("Only for you")
    assert "YARN" not in str(_rules(two.alex)).upper()

    # It decides Sam's closed accounts, never a shared one, where it would show.
    two.sam.send("PATCH", f"/v1/rules/{mine['id']}", {"status": "active"})
    [private] = _purchases(two, "lc_savings", "QUIET YARN", 1)
    [shared] = _purchases(two, "nb_hisa", "QUIET YARN", 1)
    assert two.sam.shown(private)[:2] == ("hobbies", "rule")
    assert two.sam.shown(shared)[1] != "rule"
    assert "YARN" not in str(two.alex.get("/v1/edits")).upper()


def test_a_household_rule_counts_its_hits_without_private_rows(two: Two) -> None:
    rule = two.alex.post(
        "/v1/rules",
        {"conditions": {"description": {"op": "contains", "value": "CORNER KIOSK"}},
         "actions": {"category_id": two.alex.category("dining")}, "apply_to_past": True}, 201,
    )  # fmt: skip
    two.alex.classify()
    _purchases(two, "lc_savings", "CORNER KIOSK", 1)
    _purchases(two, "nb_hisa", "CORNER KIOSK", 1)
    [found] = [r for r in two.alex.get("/v1/rules")["rules"] if r["id"] == rule["id"]]
    assert found["hits"] == 1


def test_a_rule_about_a_closed_account_is_ones_own(two: Two) -> None:
    for level in ("private", "balance_only"):
        two.level(level)
        made = two.sam.post(
            "/v1/rules",
            {"conditions": {"account_ids": [str(two.private.account)]},
             "actions": {"add_tags": ["mine"]}}, 201,
        )  # fmt: skip
        assert made["id"] not in {r["id"] for r in two.alex.get("/v1/rules")["rules"]}
        two.alex.send("PATCH", f"/v1/rules/{made['id']}", {"status": "disabled"}, 404)


def test_always_on_a_private_review_card_makes_a_rule_of_ones_own(two: Two) -> None:
    rows = _purchases(two, "lc_savings", "HUSH BOOKS")
    two.sam.post("/v1/review/decisions",
                 {"transaction_ids": rows, "category_id": two.sam.category("hobbies"),
                  "always": True})  # fmt: skip
    assert "HUSH" in str(_rules(two.sam)).upper()
    assert "HUSH" not in str(_rules(two.alex)).upper()


# ------------------------------------------------------------------ undo


def test_undo_needs_to_see_everything_the_action_changed(two: Two) -> None:
    two.level("shared")
    rows = [*_purchases(two, "lc_savings", "MIXED", 1), *_purchases(two, "nb_chequing", "MIXED", 1)]
    change = {"transaction_ids": rows, "category_id": two.alex.category("dining")}
    made = two.alex.post("/v1/transactions/bulk-edits", change)
    two.level("private")
    [listed] = [e for e in two.alex.get("/v1/edits")["edits"] if e["id"] == made["edit_id"]]
    assert listed["can_undo"] is False
    refused = two.alex.post(f"/v1/edits/{made['edit_id']}/undo", None, 409)
    assert "can't see" in refused["message"]
    two.sam.post(f"/v1/edits/{made['edit_id']}/undo")


# ------------------------------------------------------------------ the audit page


def test_the_audit_page_shows_who_and_when_but_not_what(two: Two) -> None:
    shop = _purchases(two, "lc_savings", "AUDITED", 1)[0]
    edit = two.sam.edit(shop, category_id=two.sam.category("dining"))["edit_id"]
    two.sam.send("PATCH", f"/v1/accounts/{two.private.account}", {"nickname": "Rainy day"})
    mine = _purchases(two, "nb_chequing", "AUDITED", 1)[0]
    two.sam.edit(mine, category_id=two.sam.category("dining"))
    with world(two.urls) as w:
        web_sign_in(w, "000000.rivera-alex.0001")

        def rows(query: str = "") -> list[str]:
            text = w.client.get(f"/console/audit{query}").text
            return [r for r in text.split("<tr>") if "user:" + str(two.private.sam) in r]

        shared, account, private = rows()[:3]
        assert mine in shared
        assert "ledger.categorize" in shared
        for hidden in (account, private):
            assert "Something you can't see" in hidden
            assert not any(x in hidden for x in ("account", "ledger", shop, edit, "txn"))
        # Asking for one kind must not tell which entries are of it.
        assert not any("can't see" in r for r in rows("?target_kind=account"))
        assert not any("can't see" in r for r in rows("?action=ledger.categorize"))
        assert "Intact" in w.client.post(
            "/console/audit/verify", headers={"X-CSRF-Token": csrf_token_for(
                w.client.cookies[CONSOLE_COOKIE]), **ORIGIN_HEADER}).text  # fmt: skip


# ------------------------------------------------------------------ budgets


def test_household_budgets_are_the_same_for_everyone_and_count_shared_accounts(two: Two) -> None:
    """A hidden amount must not be found by subtracting what one can see."""
    cad = {"amount": "500.00", "currency": "CAD"}
    plan: dict[str, Any] = {
        "total": cad,
        "lines": [{"category_ids": [two.alex.category("groceries")], "planned": cad}],
    }
    body = {"name": "Food", "period_type": "monthly", "start_on": "2026-12-01", "plan": plan}
    budget = two.alex.post("/v1/budgets", body, 201)
    path = f"/v1/budgets/{budget['id']}"

    def spent(who: Ledger) -> Any:
        return who.get(path, on="2026-12-10")["period"]["total"]["spent"]["amount"]

    before = spent(two.alex)
    [hidden] = _purchases(two, "lc_savings", "SECRET GROCER", 1)
    two.sam.edit(hidden, category_id=two.sam.category("groceries"))
    assert spent(two.alex) == spent(two.sam) == before
    for who in (two.alex, two.sam):
        assert hidden not in str(who.get(f"{path}/transactions"))

    picked = two.sam.send("PUT", f"{path}/picks/{hidden}", {"included": True}, 422)
    assert "not shared" in picked["message"]
    two.alex.send("PUT", f"{path}/picks/{hidden}", {"included": True}, 404)
    only = {**plan, "filter": {"account_ids": [str(two.private.account)]}}
    assert "not shared" in two.sam.post("/v1/budgets", {**body, "plan": only}, 422)["message"]

    two.level("shared")
    assert spent(two.alex) == spent(two.sam) != before


def test_a_budget_for_an_account_that_was_closed_since_keeps_its_limit(two: Two) -> None:
    """Saving the plan again must not quietly widen it to every account."""
    two.level("shared")
    cad = {"amount": "50.00", "currency": "CAD"}
    account = str(two.private.account)
    plan: dict[str, Any] = {"total": cad, "filter": {"account_ids": [account]}}
    body = {"name": "One", "period_type": "monthly", "start_on": "2026-12-01", "plan": plan}
    path = f"/v1/budgets/{two.alex.post('/v1/budgets', body, 201)['id']}"

    def spent(who: Ledger) -> Any:
        return who.get(path, on="2026-12-10")["period"]["total"]["spent"]["amount"]

    assert spent(two.alex) != "0.00"
    two.level("private")
    assert account not in str(two.alex.get(path))
    change = {"expected_version": 1, "applies": "from_next_period", "plan": {"total": cad}}
    two.alex.post(f"{path}/versions", change)
    plans = two.alex.q("SELECT filter FROM budget_version WHERE budget_id = %s",
                       (path.rpartition("/")[2],))  # fmt: skip
    assert [p["account_ids"] for (p,) in plans] == [[account], [account]]
    assert spent(two.alex) == spent(two.sam) == "0.00"
    assert two.sam.get(path)["filter"]["account_ids"] == [account]


# ------------------------------------------------------------------ /v1/sync


def drain(who: Ledger, cursor: str | None = None, limit: int = 500) -> tuple[dict[str, Any], str]:
    merged: dict[str, Any] = {"changes": {}, "deletes": {}}
    while True:
        params: dict[str, Any] = {
            "limit": limit,
            "schema": SYNC_SCHEMA,
            **({"since": cursor} if cursor else {}),
        }
        body = who.get("/v1/sync", **params)
        for part, into in merged.items():
            for entity, rows in body[part].items():
                if rows:
                    into.setdefault(entity, []).extend(rows)
        cursor = str(body["cursor"])
        if not body["has_more"]:
            return merged, cursor


def _add_rows(two: Two) -> tuple[str, str]:
    """A posted and a pending purchase in Sam's account."""
    return tuple(  # type: ignore[return-value]
        two.sam.q(
            "INSERT INTO txn (id, household_id, account_id, posted_on, authorized_at, "
            "amount_minor, currency, description_raw, dedupe_key, source, source_ref, "
            "observed_at) VALUES "
            "(gen_random_uuid(), %s, %s, CASE WHEN %s THEN DATE '2026-12-11' END, now(), "
            "-4242, 'CAD', 'HIDDEN SHOP', gen_random_uuid()::text, 'plaid', "
            "gen_random_uuid()::text, now()) "
            "RETURNING id::text",
            (two.hh, two.private.account, posted),
        )[0][0]
        for posted in (True, False)
    )


def test_a_full_load_leaves_the_private_account_out(two: Two) -> None:
    for limit in (500, 7):
        found, _ = drain(two.alex, limit=limit)
        assert str(two.private.account) not in str(found)
        assert str(two.private.connection) not in str(found)
    found, _ = drain(two.sam)
    assert str(two.private.account) in str(found)


def test_hidden_changes_do_not_arrive_as_deletes(two: Two) -> None:
    """Until M1.12 a row the person can't see was reported as deleted, with its id."""
    _, alex = drain(two.alex)
    _, sam = drain(two.sam)
    ids = _add_rows(two)
    two.sam.q("UPDATE connection SET last_success_at = now() WHERE id = %s",
              (two.private.connection,))  # fmt: skip
    found, alex = drain(two.alex, alex)
    assert found == {"changes": {}, "deletes": {}}
    found, sam = drain(two.sam, sam)
    assert {t["id"] for t in found["changes"]["txn"]} == set(ids)
    two.sam.q("DELETE FROM txn WHERE id = ANY (%s::uuid[])", (list(ids),))
    assert drain(two.alex, alex)[0] == {"changes": {}, "deletes": {}}
    assert {d["id"] for d in drain(two.sam, sam)[0]["deletes"]["txn"]} == set(ids)


def test_every_phone_reloads_when_who_sees_what_changes(two: Two) -> None:
    """A level changed while a phone is offline, and while it is loading page by page."""
    _, offline = drain(two.alex)
    halfway = str(two.alex.get("/v1/sync", limit=7, schema=SYNC_SCHEMA)["cursor"])
    _, own = drain(two.sam)
    two.level("shared")
    for who, cursor in ((two.alex, offline), (two.alex, halfway), (two.sam, own)):
        r = who.client.get("/v1/sync", params={"since": cursor, "schema": SYNC_SCHEMA})
        assert r.status_code == 410, r.text
    found, seen = drain(two.alex)
    assert str(two.private.account) in str(found["changes"]["account"])
    _add_rows(two)
    two.level("balance_only")
    assert (
        two.alex.client.get("/v1/sync", params={"since": seen, "schema": SYNC_SCHEMA}).status_code
        == 410
    )
    found, _ = drain(two.alex)
    assert str(two.private.account) in str(found["changes"]["account"])
    assert not [t for t in found["changes"]["txn"] if t["account_id"] == str(two.private.account)]


def test_another_household_keeps_its_place(two: Two, made: tuple[Any, Households, Any]) -> None:
    with ledger_app(two.urls, made[1], household=made[1].b) as other:
        _, cursor = drain(other)
        two.level("shared")
        assert drain(other, cursor)[0] == {"changes": {}, "deletes": {}}


def test_a_new_account_needs_no_reload(two: Two) -> None:
    _, cursor = drain(two.alex)
    made = two.alex.post("/v1/accounts", {"name": "Jar", "kind": "cash", "currency": "CAD"}, 201)
    found, _ = drain(two.alex, cursor)
    assert made["id"] in {a["id"] for a in found["changes"]["account"]}


def test_agreements_about_someones_bank_or_files_are_theirs(two: Two) -> None:
    """Their scope names the bank, and that there is one may be the secret."""
    sam = str(two.private.sam_person)
    for who, kinds in ((two.alex, {"ai_access"}), (two.sam, {"ai_access", "account_access"})):
        listed = {c["kind"] for c in who.get("/v1/consents") if c["person_id"] == sam}
        assert listed == kinds
        found, _ = drain(who)
        synced = {c["kind"] for c in found["changes"]["consent"] if c["person_id"] == sam}
        assert synced - {"llm_document_extraction"} == kinds
    _, cursor = drain(two.alex)
    two.sam.q("INSERT INTO consent (id, household_id, person_id, kind, granted_at) VALUES "
              "(gen_random_uuid(), %s, %s, 'email_ingest', now())", (two.hh, sam))  # fmt: skip
    assert drain(two.alex, cursor)[0] == {"changes": {}, "deletes": {}}
