"""Claude suggestions end to end with a stand-in for Claude (docs/specs/M1.8.md §3.5, §9)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Iterator, Mapping
from datetime import date
from typing import Any

import psycopg
import pytest
from alembic import command

from dollarguru.contexts.ledger.application.suggestions import (
    Answer,
    Request,
    SuggestReport,
    SuggestSettings,
    suggest,
)
from dollarguru.contexts.platform.infrastructure.dispatcher import Dispatcher
from dollarguru.contexts.platform.infrastructure.jobs import WorkerResources, configure
from dollarguru.db.engine import SessionFactory, make_engine, make_session_factory
from dollarguru.entrypoints import ledger_tasks, worker
from dollarguru.entrypoints.ledger import SqlSuggestWorkspace, categorizer, suggest_settings
from support.db import Households, Urls, alembic_config
from support.ledger_app import NOW, Ledger, ledger_app, uid


class FakeClaude:
    def __init__(
        self, answers: Mapping[str, str], during: Callable[[], None] | None = None, cost: int = 100
    ) -> None:
        self.settings = SuggestSettings()
        self.answers, self.during, self.cost = answers, during, cost
        self.asked: list[Mapping[str, object]] = []
        self.calls = 0

    async def ask(self, request: Request) -> Answer:
        self.calls += 1
        self.asked += request.items
        if self.during:
            self.during()
        said = [
            {"n": i["n"], "category": self.answers.get(str(i["description"]), "unsure")}
            for i in request.items
        ]
        return Answer("claude-haiku-5-5", self.cost, 10, {"answers": said})


@pytest.fixture(scope="module")
def loaded(
    fresh_db_factory: Callable[[], Urls], household_loader: Callable[[Urls], Households]
) -> tuple[Urls, Households]:
    u = fresh_db_factory()
    command.upgrade(alembic_config(u.owner), "head")
    return u, household_loader(u)


@pytest.fixture(scope="module")
def shared(loaded: tuple[Urls, Households]) -> Iterator[Ledger]:
    with ledger_app(*loaded) as made:
        yield made


@pytest.fixture
def led(shared: Ledger) -> Ledger:
    shared.reset()
    return shared


def agree(led: Ledger, *people: str) -> None:
    for person in people:
        led.q(
            "INSERT INTO consent (id, household_id, person_id, kind, granted_at) "
            "VALUES (%s, %s, %s, 'llm_categorization', now())",
            (uuid.uuid4(), led.hh.a, uid("person", person)),
        )


def withdraw(led: Ledger) -> None:
    led.q(
        "UPDATE consent SET revoked_at = now() WHERE kind = 'llm_categorization' "
        "AND revoked_at IS NULL AND household_id = %s",
        (led.hh.a,),
    )


def on_worker[T](led: Ledger, work: Callable[[SessionFactory], Awaitable[T]]) -> T:
    async def go() -> T:
        engine = make_engine(led.urls.app, pool_size=2)
        try:
            return await work(make_session_factory(engine))
        finally:
            await engine.dispose()

    return asyncio.run(go())


def ask(led: Ledger, claude: FakeClaude) -> SuggestReport:
    return on_worker(
        led,
        lambda s: suggest(SqlSuggestWorkspace(s), led.hh.a, claude, claude.settings, now=NOW),
    )


def test_off_until_every_owner_agreed(led: Ledger) -> None:
    led.add_row("nb_chequing", -900, date(2026, 12, 1), "ZZQ KIOSK")  # owned by both
    claude = FakeClaude({})
    assert led.classify().unanswered == 0
    assert ask(led, claude).calls == 0
    agree(led, "alex")
    led.classify()
    ask(led, claude)
    assert "TEST ZZQ KIOSK" not in {i["description"] for i in claude.asked}
    agree(led, "sam")
    assert led.classify().unanswered >= 1
    ask(led, claude)
    assert "TEST ZZQ KIOSK" in {i["description"] for i in claude.asked}


def test_only_three_facts_leave_and_never_a_name_or_transfer(led: Ledger) -> None:
    agree(led, "alex", "sam")
    day = date(2026, 12, 1)
    led.add_row("maplecard_visa", -900, day, "ZZQ KIOSK 4155551234")
    led.add_row("maplecard_visa", -900, day, "PIANO WITH MAYA")
    led.add_row("nb_chequing", -900, day, "INTERAC E-TRANSFER ZORBLAT")
    led.add_row("nb_hisa", -900, day, "OPTED OUT SHOP")
    path = f"/v1/accounts/{uid('account', 'nb_hisa')}/ai-exclusion"
    assert led.get("/v1/ai-exclusions") == {"account_ids": []}
    assert led.send("PUT", path, {"excluded": True})["excluded"] is True
    assert led.get("/v1/ai-exclusions") == {"account_ids": [str(uid("account", "nb_hisa"))]}
    led.classify()
    claude = FakeClaude({})
    ask(led, claude)
    assert all(set(i) == {"n", "description", "money", "account"} for i in claude.asked)
    said = " ".join(str(i["description"]) for i in claude.asked).lower()
    assert "zzq kiosk" in said
    for private in ("4155551234", "maya", "rivera", "zorblat", "opted"):
        assert private not in said


def test_a_suggestion_waits_for_a_person_and_is_asked_once(led: Ledger) -> None:
    agree(led, "alex", "sam")
    rows = [led.add_row("maplecard_visa", -900, date(2026, 12, d), "ZZQ KIOSK") for d in (1, 2)]
    led.classify()
    claude = FakeClaude({"TEST ZZQ KIOSK": "dining"})
    report = ask(led, claude)
    assert (report.answered, report.calls) == (1, 1)
    led.classify()
    assert led.shown(rows[0]) == ("dining", "claude", "spend")
    shown = led.detail(rows[0])
    assert (shown["transaction"]["estimate"], shown["transaction"]["needs_review"]) == (True, True)
    assert shown["why"] == "Suggested by Claude, waiting for you to confirm"
    [card] = [c for c in led.get("/v1/review")["cards"] if set(c["transaction_ids"]) == set(rows)]
    assert (card["kind"], card["category_id"]) == ("suggestion", led.category("dining"))
    assert ask(led, claude).calls == 0  # answers, "unsure" too, are kept
    [(cost, calls)] = led.q(
        "SELECT sum(cost_micros), count(*) FROM llm_usage WHERE household_id = %s "
        "AND purpose = 'categorization'",
        (led.hh.a,),
    )
    assert (cost, calls) == (15, 1)

    body = {"transaction_ids": card["transaction_ids"], "category_id": card["category_id"]}
    led.post("/v1/review/decisions", body)
    withdraw(led)
    led.classify()
    assert led.shown(rows[0])[1] == "person"


def test_withdrawing_mid_run_keeps_no_answers_and_clears_suggestions(led: Ledger) -> None:
    agree(led, "alex", "sam")
    row = led.add_row("maplecard_visa", -900, date(2026, 12, 1), "ZZQ KIOSK")
    led.classify()
    claude = FakeClaude({"TEST ZZQ KIOSK": "dining"}, during=lambda: withdraw(led))
    report = ask(led, claude)
    assert (report.calls, report.stopped) == (1, "consent_withdrawn")
    count = "SELECT count(*) FROM {} WHERE household_id = %s"
    assert led.q(count.format("category_suggestion"), (led.hh.a,)) == [(0,)]
    assert led.q(
        "SELECT count(*) FROM llm_usage WHERE purpose = 'categorization' AND household_id = %s",
        (led.hh.a,),
    ) == [(1,)]  # it was spent all the same

    agree(led, "alex", "sam")
    ask(led, FakeClaude({"TEST ZZQ KIOSK": "dining"}))
    led.classify()
    assert led.shown(row)[1] == "claude"
    withdraw(led)
    led.classify()
    assert led.shown(row)[:2] == ("uncategorized", "none")


def test_the_monthly_cap_stops_the_run(led: Ledger) -> None:
    agree(led, "alex", "sam")
    led.add_row("maplecard_visa", -900, date(2026, 12, 1), "ZZQ KIOSK")
    led.classify()
    dear = FakeClaude({}, cost=20_000_000)  # US$2 at US$0.10 per million tokens
    assert ask(led, dear).calls == 1
    led.add_row("maplecard_visa", -900, date(2026, 12, 1), "QUUX STAND")
    led.classify()
    again = ask(led, dear)
    assert (again.calls, again.stopped) == (0, "cap_reached")


def test_the_jobs_chain_from_consent_to_categories(led: Ledger) -> None:
    row = led.add_row("maplecard_visa", -900, date(2026, 12, 1), "ZZQ KIOSK")
    led.classify()
    agree(led, "alex", "sam")
    with psycopg.connect(led.urls.admin) as c:
        c.execute(
            "INSERT INTO outbox_event (household_id, aggregate, aggregate_id, type, payload) "
            "VALUES (%s, 'consent', %s, 'ConsentGranted', "
            '\'{"kind": "llm_categorization"}\')',
            (led.hh.a, uuid.uuid4()),
        )

    async def dispatch(sessions: SessionFactory) -> None:
        other = make_engine(led.urls.dispatcher, pool_size=1)
        try:
            await Dispatcher(
                app_sessions=sessions,
                dispatcher_sessions=make_session_factory(other),
                registry=worker.REGISTRY,
            ).run_once()
        finally:
            await other.dispose()

    on_worker(led, dispatch)
    assert led.queued() == 1

    def job(name: str) -> None:
        async def go(sessions: SessionFactory) -> None:
            configure(WorkerResources(sessions, sessions, _Clock()))
            try:
                if name == "classify":
                    await ledger_tasks.classify(str(led.hh.a), "0001-01-01", "9999-12-31")
                else:
                    await ledger_tasks.suggest_categories(str(led.hh.a))
            finally:
                configure(None)

        on_worker(led, go)

    job("classify")
    assert led.queued("ledger:suggest_categories") == 0  # no Claude client: stays off
    job("suggest")
    ledger_tasks.configure(FakeClaude({"TEST ZZQ KIOSK": "dining"}))
    try:
        job("classify")
        assert led.queued("ledger:suggest_categories") == 1
        job("suggest")
        job("classify")
    finally:
        ledger_tasks.configure(None)
    assert led.shown(row)[:2] == ("dining", "claude")


class _Clock:
    def now(self) -> Any:
        return NOW

    def today(self, tz: object = None) -> Any:  # pragma: no cover - unused
        return NOW.date()


def test_no_key_means_no_client(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DG_SECRETS_DIR", "DG_SECRET_STORE"):
        monkeypatch.delenv(name, raising=False)
    assert categorizer() is None
    settings = suggest_settings(
        {"DG_LLM_CATEGORIES_MONTHLY_CAP_USD": "0.25", "DG_LLM_MONTHLY_CAP_USD": "3"}
    )
    assert (settings.monthly_cap_micros, settings.household_cap_micros) == (250_000, 3_000_000)
