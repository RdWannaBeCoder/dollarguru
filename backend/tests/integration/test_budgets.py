"""Budgets over HTTP on the Rivera household, as of Dec 12, 2026 (docs/specs/M1.9.md §8)."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from alembic import command

from dollarguru.core.clock import FixedClock
from support.db import Households, Urls, alembic_config
from support.ledger_app import DATA, NOW, Ledger, ledger_app, txn, uid
from support.privacy import open_accounts, set_level, users

GROCERY_RUN = txn("t1207_riverside")  # Dec 7, -124.70
ROWS = 20_000


@pytest.fixture(scope="module")
def loaded(
    fresh_db_factory: Callable[[], Urls], household_loader: Callable[[Urls], Households]
) -> tuple[Urls, Households]:
    urls = fresh_db_factory()
    command.upgrade(alembic_config(urls.owner), "head")
    hh = household_loader(urls)
    open_accounts(urls, hh.a)
    return urls, hh


def set_clock(led: Ledger) -> None:
    led.client.app.state.connectivity.clock = FixedClock(NOW)  # type: ignore[attr-defined]


@pytest.fixture(scope="module")
def app(loaded: tuple[Urls, Households]) -> Iterator[Ledger]:
    with ledger_app(*loaded) as made:
        set_clock(made)
        yield made


@pytest.fixture
def led(app: Ledger) -> Iterator[Ledger]:
    """The seeded categories, and no budgets. Edits are undone after each test."""
    app.q("DELETE FROM budget")
    yield app
    app.q("DELETE FROM budget")
    app.q("DELETE FROM transfer_link WHERE method = 'user'")
    app.q("DELETE FROM txn_annotation WHERE edit_id IS NOT NULL")
    app.q("DELETE FROM txn WHERE description_raw LIKE 'TEST %%'")


def cad(amount: str) -> dict[str, str]:
    return {"amount": amount, "currency": "CAD"}


def line(led: Ledger, planned: str, *keys: str, **more: Any) -> dict[str, Any]:
    return {"category_ids": [led.category(k) for k in keys], "planned": cad(planned), **more}


def make(led: Ledger, total: str, *lines: dict[str, Any], **more: Any) -> Any:
    plan = {"total": cad(total), "lines": list(lines), **more.pop("plan", {})}
    body = {"name": "Test", "period_type": "monthly", "start_on": "2026-11-01", "plan": plan}
    return led.post("/v1/budgets", body | more, 201)


def household(led: Ledger) -> Any:
    """The fixture's own household budget."""
    stored = DATA["later_phase"]["budgets"][0]
    lines = [line(led, x["planned"], *x["categories"]) for x in stored["lines"]]
    return make(led, stored["planned_total"], *lines, name=stored["name"],
                start_on=str(stored["start_on"]))  # fmt: skip


def spent(budget: Any) -> str:
    return budget["period"]["total"]["spent"]["amount"]


def reload(led: Ledger, budget: Any, **params: Any) -> Any:
    return led.get(f"/v1/budgets/{budget['id']}", **params)


def expected(key: str) -> Any:
    return next(x["value"] for x in DATA["expectations"] if x["id"] == key)


def test_rivera_golden(led: Ledger) -> None:
    b = household(led)
    period, groceries, dining = b["period"], *(x["figures"] for x in b["period"]["lines"])
    assert spent(b) == expected("december_budget_spent")
    assert (period["days_elapsed"], period["days"]) == (12, 31)
    assert groceries["spent"]["amount"] == expected("groceries_dec")
    assert dining["spent"]["amount"] == expected("dining_dec")
    assert str(groceries["used_percent"]) == expected("groceries_dec_pct")
    assert str(dining["used_percent"]) == expected("dining_dec_pct")
    found = {"groceries": groceries["projected"]["amount"], "dining": dining["projected"]["amount"]}
    assert found == expected("budget_projections")
    assert [groceries["status"], dining["status"]] == ["heading_over", "heading_over"]
    assert (period["history_periods"], period["early_estimate"]) == (1, True)
    assert period["total"]["pending"]["amount"] == "3.00"
    assert b["engine_version"] == "budgets/1"
    assert b["inputs_hash"].startswith("sha256:")

    travel = make(led, "12000.00", line(led, "12000.00", "travel"), period_type="annual",
                  start_on="2026-01-01", end_on="2026-12-31")  # fmt: skip
    figures = travel["period"]["lines"][0]["figures"]
    assert figures["spent"]["amount"] == expected("travel_2026")
    assert str(figures["used_percent"]) == expected("travel_2026_pct")
    assert figures["projected"] is None
    assert [x["id"] for x in led.get("/v1/budgets")["budgets"]] == [b["id"], travel["id"]]


def test_the_golden_budget_loses_exactly_what_a_closed_account_paid(led: Ledger) -> None:
    """M1.12 §3.4: the same number for everyone, without the purchases nobody else can see."""
    b = household(led)
    [(paid,)] = led.q(
        "SELECT -sum(s.amount_minor) FROM txn_current t JOIN txn_split s ON s.txn_id = t.id "
        "JOIN category g ON g.id = s.category_id WHERE t.account_id = %s "
        "AND t.posted_on BETWEEN '2026-12-01' AND '2026-12-31' "
        "AND s.version = (SELECT max(version) FROM txn_annotation a WHERE a.txn_id = t.id) "
        "AND g.grp IN ('essential', 'discretionary') AND g.key <> 'uncategorized'",
        (uid("account", "lc_savings"),),
    )
    _, sam = users(led.urls.admin, led.hh.a)
    set_level(led.urls, led.hh.a, sam, uid("account", "lc_savings"), "private")
    try:
        assert paid > 0
        assert Decimal(spent(reload(led, b))) == Decimal("4870.00") - Decimal(paid) / 100
    finally:
        set_level(led.urls, led.hh.a, sam, uid("account", "lc_savings"), "shared")


def test_spent_equals_a_separate_sum(led: Ledger) -> None:
    """INV-09, against SQL that shares nothing with the service."""
    b = household(led)
    for month in (11, 12):
        [(minor,)] = led.q(
            "SELECT -sum(s.amount_minor) FROM txn t JOIN txn_annotation a ON a.txn_id = t.id "
            "AND a.version = (SELECT max(version) FROM txn_annotation WHERE txn_id = t.id) "
            "JOIN txn_split s ON s.txn_id = t.id AND s.version = a.version "
            "JOIN category c ON c.id = s.category_id "
            "WHERE t.household_id = %s AND extract(month FROM t.posted_on) = %s "
            "AND extract(year FROM t.posted_on) = 2026 AND a.property_id IS NULL "
            "AND c.grp IN ('essential', 'discretionary') AND NOT a.is_excluded",
            (led.hh.a, month),
        )
        shown = reload(led, b, on=f"2026-{month}-05")
        assert Decimal(spent(shown)) == Decimal(int(minor)) / 100


def test_ledger_changes_show_at_once(led: Ledger) -> None:
    b = household(led)
    path = f"/v1/budgets/{b['id']}/transactions"
    groceries = b["period"]["lines"][0]["id"]
    before = led.get(path, line=groceries)
    assert GROCERY_RUN in {x["transaction"]["id"] for x in before["transactions"]}
    rest = led.get(path, line="rest")
    assert rest["total"] > 0
    assert {x["line_id"] for x in rest["transactions"]} == {None}
    led.get(path, 422, line="everything")
    edit = led.edit(GROCERY_RUN, category_id=led.category("dining"))
    shown = reload(led, b)
    assert [x["figures"]["spent"]["amount"] for x in shown["period"]["lines"]] == [
        "487.30",
        "579.70",
    ]
    assert spent(shown) == "4870.00"
    led.post(f"/v1/edits/{edit['edit_id']}/undo")
    assert reload(led, b)["period"]["lines"][0]["figures"]["spent"]["amount"] == "612.00"
    led.edit(GROCERY_RUN, excluded=True)
    assert spent(reload(led, b)) == "4745.30"
    led.edit(GROCERY_RUN, excluded=False)

    led.add_row("nb_chequing", -10_000, date(2026, 11, 3), "LATE PURCHASE")
    led.add_row("nb_chequing", 500_000, date(2026, 12, 3), "WHO KNOWS")
    shown = reload(led, b)
    assert spent(shown) == "4870.00"  # an unsorted deposit never hides spending
    late = led.get(f"/v1/budgets/{b['id']}/periods")["periods"]
    assert late[0] == shown["period"]
    assert Decimal(late[1]["total"]["spent"]["amount"]) == Decimal("9010.55")
    assert late[1]["unsorted_count"] >= 1


def test_savings_count_once_and_only_with_a_line(led: Ledger) -> None:
    plain = make(led, "9000.00")
    saving = make(led, "9000.00", line(led, "5000.00", "savings"))
    figures = saving["period"]["lines"][0]["figures"]
    assert figures["spent"]["amount"] == "1360.00"  # RESP 150 + RRSP 1210, out of chequing
    assert Decimal(spent(saving)) - Decimal(spent(plain)) == Decimal("1360.00")


def test_plan_changes_leave_the_past_alone(led: Ledger) -> None:
    b = make(led, "1000.00", line(led, "400.00", "groceries", carry={"rollover": "unused"}))
    path = f"/v1/budgets/{b['id']}/versions"
    kept = b["period"]["lines"][0]["id"]
    assert b["period"]["lines"][0]["figures"]["carried_in"]["amount"] == "0.00"  # Nov: 897 spent
    change = {
        "expected_version": 1,
        "applies": "this_period_only",
        "plan": {"total": cad("2000.00"), "lines": [line(led, "700.00", "groceries", id=kept)]},
    }
    once = led.post(path, change)
    assert (once["version"], once["period"]["total"]["planned"]["amount"]) == (2, "2000.00")
    assert led.post(path, change, 409)["code"] == "conflict"
    later = change | {"expected_version": 2, "applies": "from_next_period",
                      "plan": {"total": cad("3000.00")}}  # fmt: skip
    led.post(path, later)
    planned = [
        reload(led, b, on=day)["period"]["total"]["planned"]["amount"]
        for day in ("2026-11-30", "2026-12-01", "2027-01-01", "2027-06-01")
    ]
    assert planned == ["1000.00", "2000.00", "3000.00", "3000.00"]


def test_picks(led: Ledger) -> None:
    b = make(led, "500.00", plan={"filter": {"by_hand": True}})
    path = f"/v1/budgets/{b['id']}/picks/{GROCERY_RUN}"
    assert spent(b) == "0.00"
    led.send("PUT", path, {"included": True})
    assert spent(reload(led, b)) == "124.70"
    [where] = led.get(f"/v1/transactions/{GROCERY_RUN}/budgets")["budgets"]
    assert (where["choice"], where["counted"], where["period_start"]) == (
        "added", cad("124.70"), "2026-12-01",
    )  # fmt: skip
    led.send("PUT", path, {"included": True, "count_on": "2026-11-20"})
    assert spent(reload(led, b)) == "0.00"
    assert spent(reload(led, b, on="2026-11-20")) == "124.70"
    led.send("PUT", path, {"included": True, "count_on": "2026-10-01"}, 422)
    led.send("DELETE", path)
    assert spent(reload(led, b, on="2026-11-20")) == "0.00"

    everything = make(led, "500.00")
    led.send("PUT", f"/v1/budgets/{everything['id']}/picks/{GROCERY_RUN}", {"included": False})
    assert Decimal(spent(everything)) - Decimal(spent(reload(led, everything))) == Decimal("124.70")
    led.send("PUT", f"/v1/budgets/{b['id']}/picks/{uuid.uuid4()}", {"included": True}, 404)


def test_a_pick_follows_a_pending_row_when_it_posts(led: Ledger) -> None:
    b = make(led, "500.00", plan={"filter": {"by_hand": True}})
    pending = led.add_row("nb_chequing", -2_000, None, "PENDING LUNCH")
    led.q("UPDATE txn SET authorized_at = '2026-12-10T18:00Z' WHERE id = %s", (pending,))
    led.send("PUT", f"/v1/budgets/{b['id']}/picks/{pending}", {"included": True})
    total = reload(led, b)["period"]["total"]
    assert (total["spent"]["amount"], total["pending"]["amount"]) == ("0.00", "20.00")
    posted = led.add_row("nb_chequing", -2_300, date(2026, 12, 11), "POSTED LUNCH")
    led.q("UPDATE txn SET superseded_by = %s WHERE id = %s", (posted, pending))
    assert spent(reload(led, b)) == "23.00"
    led.send("PUT", f"/v1/budgets/{b['id']}/picks/{pending}", {"included": False}, 404)
    led.send("PUT", f"/v1/budgets/{b['id']}/picks/{posted}", {"included": False})
    assert spent(reload(led, b)) == "0.00"


def test_an_event_by_tag(led: Ledger) -> None:
    flight = txn("t0214_air")
    led.edit(flight, tags=["japan"])
    b = make(led, "5000.00", period_type="event", start_on="2026-12-01", end_on="2026-12-20",
             plan={"filter": {"tags": ["japan"]}})  # fmt: skip
    assert spent(b) == "2480.00"  # bought in February


def test_other_currencies(led: Ledger) -> None:
    base = Decimal(spent(make(led, "9000.00")))
    day = date(2026, 12, 6)  # a Sunday: Friday's rate applies
    rate = Decimal("1.4000")
    led.q("DELETE FROM fx_rate WHERE base = 'USD' AND as_of BETWEEN '2026-11-20' AND '2026-12-12'")
    usd = led.add_row("nb_chequing", -10_000, day, "USD THING")
    led.q("UPDATE txn SET currency = 'USD' WHERE id = %s", (usd,))
    b = make(led, "9000.00")
    assert (Decimal(spent(b)), b["unconverted_count"]) == (base, 1)
    led.q(
        "INSERT INTO fx_rate (base, quote, as_of, rate, source, source_ref) "
        "VALUES ('USD', 'CAD', '2026-12-04', %s, 'boc_valet', 'test')",
        (rate,),
    )
    b = reload(led, b)
    assert (Decimal(spent(b)) - base, b["unconverted_count"]) == (Decimal("140.00"), 0)


def test_settings_and_suggestions(led: Ledger) -> None:
    first, second = make(led, "10.00", on_home=True), make(led, "20.00", on_home=True)
    assert [x["on_home"] for x in led.get("/v1/budgets")["budgets"]] == [False, True]
    path = f"/v1/budgets/{first['id']}"
    assert led.send("PATCH", path, {"name": " Mine ", "on_home": True})["name"] == "Mine"
    assert reload(led, second)["on_home"] is False
    assert led.send("PATCH", path, {"archived": True})["on_home"] is False
    led.send("PATCH", path, {"on_home": True}, 422)
    assert [x["id"] for x in led.get("/v1/budgets")["budgets"]] == [second["id"]]
    assert len(led.get("/v1/budgets", archived=True)["budgets"]) == 2
    refused = {"expected_version": 1, "applies": "from_this_period", "plan": {"total": cad("1")}}
    led.post(f"{path}/versions", refused, 422)
    usual = led.get("/v1/budget-suggestions")
    assert usual["months"] == 1
    amounts = {x["category_id"]: x["amount"]["amount"] for x in usual["categories"]}
    assert amounts[led.category("groceries")] == "897.00"


@pytest.mark.parametrize(
    "change",
    [
        {"start_on": "2026-11-01", "period_type": "event"},
        {"period_type": "semimonthly"},
        {"plan": {"total": {"amount": "1.00", "currency": "USD"}}},
        {"plan": {"total": {"amount": "-1.00", "currency": "CAD"}}},
        {"plan": {"total": {"amount": "1.00", "currency": "CAD"}, "thresholds": [0]}},
        {"plan": {"total": {"amount": "1.00", "currency": "CAD"},
                  "filter": {"account_ids": [str(uuid.uuid4())]}}},
    ],
)  # fmt: skip
def test_refused_budgets(led: Ledger, change: dict[str, Any]) -> None:
    body = {"name": "x", "period_type": "monthly", "start_on": "2026-11-01",
            "plan": {"total": cad("1.00")}}  # fmt: skip
    assert led.post("/v1/budgets", body | change, 422)["code"] == "invalid_input"


def test_refused_lines(led: Ledger) -> None:
    def refused(*lines: dict[str, Any]) -> str:
        body = {"name": "x", "period_type": "monthly", "start_on": "2026-11-01",
                "plan": {"total": cad("100.00"), "lines": list(lines)}}  # fmt: skip
        return led.post("/v1/budgets", body, 422)["message"]

    assert "not spending" in refused(line(led, "1", "salary"))
    assert "business rows" in refused(line(led, "1", "rental_repairs"))
    assert "more than the total" in refused(line(led, "101", "groceries"))
    assert "two lines" in refused(line(led, "1", "groceries"), line(led, "1", "groceries"))
    assert "needs a name" in refused(line(led, "1", "groceries", "dining"))
    assert "no such line" in refused(line(led, "1", "groceries", id=str(uuid.uuid4())))
    unknown = {"category_ids": [str(uuid.uuid4())], "planned": cad("1")}
    assert "no such category" in refused(unknown)


def test_roles_and_households(loaded: tuple[Urls, Households], led: Ledger) -> None:
    b = household(led)
    with ledger_app(*loaded, role="viewer") as viewer:
        set_clock(viewer)
        assert spent(reload(viewer, b)) == "4870.00"
        viewer.send("PATCH", f"/v1/budgets/{b['id']}", {"name": "x"}, 403)
    with ledger_app(*loaded, household=loaded[1].b) as other:
        set_clock(other)
        assert other.get("/v1/budgets")["budgets"] == []
        other.get(f"/v1/budgets/{b['id']}", 404)
        other.send("PATCH", f"/v1/budgets/{b['id']}", {"name": "x"}, 404)
        mine = make(other, "5.00")
        other.send("PUT", f"/v1/budgets/{mine['id']}/picks/{GROCERY_RUN}", {"included": True}, 404)
        foreign = {"category_ids": [_own_category(led)], "planned": cad("1")}
        body = {"name": "x", "period_type": "monthly", "start_on": "2026-11-01",
                "plan": {"total": cad("1"), "lines": [foreign]}}  # fmt: skip
        other.post("/v1/budgets", body, 422)


def _own_category(led: Ledger) -> str:
    ident = uuid.uuid4()
    led.q("INSERT INTO category (id, household_id, name, grp) VALUES (%s, %s, 'Mine', 'essential')",
          (ident, led.hh.a))  # fmt: skip
    return str(ident)


def test_a_change_is_audited_and_sent_once(led: Ledger) -> None:
    body = {"name": "Once", "period_type": "monthly", "start_on": "2026-11-01",
            "plan": {"total": cad("1.00")}}  # fmt: skip
    headers = {"Idempotency-Key": f"budget-{uuid.uuid4()}"}
    made = [led.client.post("/v1/budgets", json=body, headers=headers).json() for _ in range(2)]
    assert made[0] == made[1]
    [(count,)] = led.q(
        "SELECT count(*) FROM audit_log WHERE action = 'budget.created' AND target_id = %s",
        (made[0]["id"],),
    )
    assert count == 1


def test_ten_budgets_over_a_long_history(led: Ledger) -> None:
    led.q(
        "INSERT INTO txn (id, household_id, account_id, posted_on, amount_minor, currency, "
        "description_raw, dedupe_key, source, source_ref, observed_at) "
        "SELECT uuidv7(), %s, %s, DATE '2026-12-12' - (n / 12), -(n %% 9000) - 100, 'CAD', "
        "'TEST SPEED', 'budget-speed-' || n, 'plaid', 'budget-speed-' || n, now() "
        "FROM generate_series(1, %s) AS n",
        (led.hh.a, uid("account", "maplecard_visa"), ROWS),
    )
    led.q("ANALYZE")
    oldest = date(2026, 12, 12) - timedelta(days=ROWS // 12)

    def ten(**more: Any) -> float:
        led.q("DELETE FROM budget")
        for _ in range(10):
            make(led, "9000.00", line(led, "400.00", "groceries"), start_on=str(oldest), **more)
        took: list[float] = []
        for _ in range(3):  # the best of three: a busy machine is not a slow query
            start = time.perf_counter()
            assert len(led.get("/v1/budgets")["budgets"]) == 10
            took.append(time.perf_counter() - start)
        return min(took)

    usual = ten()
    # Rollover since the first day makes every budget read all of it: the slowest there is.
    slowest = ten(plan={"everything_else_carry": {"rollover": "both"}})
    print(f"ten budgets took {usual:.2f} s, with rollover {slowest:.2f} s")  # noqa: T201
    assert usual < 1
    assert slowest < 4
