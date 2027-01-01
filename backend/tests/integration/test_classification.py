"""M1.8 categorization and transfers on Postgres 19 (docs/specs/M1.8.md §9), Rivera household."""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
import yaml
from alembic import command

from dollarguru.contexts.connectivity.application import entries, health
from dollarguru.contexts.connectivity.domain import plaid
from dollarguru.contexts.connectivity.domain.adapter import RawItem, TxnFact
from dollarguru.contexts.ledger.application import manual, projection
from dollarguru.contexts.ledger.application.classification import (
    ClassifyReport,
    classify,
    coverage,
)
from dollarguru.contexts.ledger.application.projection import TxnInput
from dollarguru.contexts.ledger.infrastructure.classify_store import SqlClassifyStore
from dollarguru.contexts.ledger.infrastructure.store import SqlLedgerStore
from dollarguru.contexts.platform.infrastructure.dispatcher import Dispatcher
from dollarguru.contexts.platform.infrastructure.jobs import WorkerResources, configure
from dollarguru.contexts.platform.infrastructure.ops_store import inv01_problems
from dollarguru.core.currency import Currency
from dollarguru.core.ids import HouseholdId, SystemIdGenerator
from dollarguru.core.money import Money
from dollarguru.core.provenance import Certainty, DataSource
from dollarguru.db.engine import SessionFactory, make_engine, make_session_factory
from dollarguru.db.session import household_scope, system_scope
from dollarguru.engines.transfers import INVESTMENT_KINDS
from dollarguru.entrypoints import cli, ledger_tasks, worker
from dollarguru.entrypoints.connectivity import SqlWorkspace
from dollarguru.entrypoints.ledger import ALL_DAYS
from support.db import Households, Urls, alembic_config

REPO = Path(__file__).resolve().parents[3]
DATA: dict[str, Any] = yaml.safe_load((REPO / "seed" / "rivera_household.yaml").read_text())
NS = uuid.UUID(DATA["meta"]["id_namespace"])
NOW = datetime(2026, 12, 12, 14, 41, tzinfo=UTC)
ALL = ALL_DAYS
CAD = Currency("CAD", 2)
IDS = SystemIdGenerator()


class Clock:
    def now(self) -> datetime:
        return NOW


def uid(kind: str, key: str) -> uuid.UUID:
    return uuid.uuid5(NS, f"{kind}:{key}")


@dataclass
class Env:
    urls: Urls
    hh: Households
    sessions: SessionFactory


@pytest.fixture(scope="module")
def loaded(
    fresh_db_factory: Callable[[], Urls], household_loader: Callable[[Urls], Households]
) -> tuple[Urls, Households]:
    u = fresh_db_factory()
    command.upgrade(alembic_config(u.owner), "head")
    return u, household_loader(u)


@pytest.fixture
async def env(loaded: tuple[Urls, Households]) -> AsyncIterator[Env]:
    """Rivera A as the bank sent it: every category, link and rule is gone before each test."""
    urls, hh = loaded
    with psycopg.connect(urls.admin) as c, c.transaction():
        for sql in (
            "DELETE FROM transfer_link WHERE household_id = %s",
            "DELETE FROM txn_annotation WHERE household_id = %s",
            "DELETE FROM txn_enrichment WHERE household_id = %s",
            "DELETE FROM rule WHERE household_id = %s",
            "DELETE FROM txn_duplicate_review WHERE household_id = %s",
            "UPDATE txn SET superseded_by = NULL WHERE household_id = %s "
            "AND superseded_by IN (SELECT id FROM txn WHERE description_raw LIKE 'TEST %%')",
            "DELETE FROM txn WHERE description_raw LIKE 'TEST %%' AND household_id = %s",
            "DELETE FROM outbox_event WHERE household_id = %s",
            "DELETE FROM procrastinate_jobs WHERE task_name = 'ledger:classify' "
            "AND args->>'household_id' = %s::text",
        ):
            c.execute(sql, (hh.a,))
    engine = make_engine(urls.app, pool_size=3)
    yield Env(urls, hh, make_session_factory(engine))
    await engine.dispose()


def q(env: Env, sql: str, params: tuple[object, ...] = ()) -> list[tuple[Any, ...]]:
    with psycopg.connect(env.urls.admin) as c:
        return list(c.execute(sql, params).fetchall())  # type: ignore[arg-type]


async def run(env: Env, span: tuple[date, date] | None = ALL) -> ClassifyReport:
    async with household_scope(env.sessions, HouseholdId(env.hh.a)) as session:
        return await classify(SqlClassifyStore(session), span, now=NOW)


def current(env: Env) -> dict[uuid.UUID, tuple[str, str, str, bool, str, int]]:
    """txn -> category, step, reason, needs_review, kind, version"""
    rows = q(
        env,
        "SELECT a.txn_id, c.key, a.step, a.reason, a.needs_review, t.kind::text, a.version "
        "FROM txn_annotation a JOIN txn t ON t.id = a.txn_id "
        "JOIN txn_split s ON s.txn_id = a.txn_id AND s.version = a.version "
        "JOIN category c ON c.id = s.category_id WHERE a.household_id = %s AND a.version = "
        "(SELECT max(version) FROM txn_annotation x WHERE x.txn_id = a.txn_id)",
        (env.hh.a,),
    )
    return {r[0]: (r[1], r[2], r[3], r[4], r[5], r[6]) for r in rows}


def links(env: Env) -> dict[tuple[uuid.UUID, uuid.UUID], str]:
    rows = q(
        env,
        "SELECT out_txn_id, in_txn_id, status FROM transfer_link WHERE household_id = %s",
        (env.hh.a,),
    )
    return {(r[0], r[1]): r[2] for r in rows}


async def apply(
    env: Env,
    *txns: TxnInput,
    removals: tuple[tuple[uuid.UUID, uuid.UUID, datetime], ...] = (),
) -> projection.ApplyReport:
    async with household_scope(env.sessions, HouseholdId(env.hh.a)) as session:
        return await projection.apply(SqlLedgerStore(session), IDS, txns, [], removals=removals)


def bank_row(
    account: str, amount: int, day: date | None, wording: str = "", **more: Any
) -> TxnInput:
    """A synced row; a description starting with TEST is cleaned up before the next test."""
    external = more.pop("external_id", None) or f"test-{uuid.uuid4()}"
    return TxnInput(
        txn_id=more.pop("txn_id", None) or uuid.uuid4(),
        account_id=uid("account", account),
        connection_id=None,
        raw_record_id=uuid.uuid4(),
        external_id=external,
        identity=f"none|{external}",
        source=DataSource.PLAID,
        certainty=Certainty.REPORTED,
        amount=Money(amount, CAD),
        description=f"TEST {wording}".strip(),
        posted_on=day,
        observed_at=more.pop("observed_at", NOW),
        authorized_at=more.pop("authorized_at", None),
        **more,
    )


def edit(env: Env, txn_id: uuid.UUID, *splits: tuple[str, int], version: int = 1) -> None:
    """What PR 2's edit endpoint will write: a person's version."""
    with psycopg.connect(env.urls.admin) as c, c.transaction():
        c.execute(
            "INSERT INTO txn_annotation (txn_id, version, household_id, note, tags, author) "
            "VALUES (%s, %s, %s, 'mine', '{gift}', 'user:test')",
            (txn_id, version, env.hh.a),
        )
        for line, (category, amount) in enumerate(splits, start=1):
            c.execute(
                "INSERT INTO txn_split (txn_id, version, line, household_id, category_id, "
                "amount_minor) SELECT %s, %s, %s, %s, id, %s FROM category "
                "WHERE key = %s AND household_id IS NULL",
                (txn_id, version, line, env.hh.a, amount, category),
            )


def add_rule(env: Env, priority: int, conditions: str, actions: str) -> uuid.UUID:
    rule_id = uuid.uuid4()
    with psycopg.connect(env.urls.admin) as c:
        c.execute(
            "INSERT INTO rule (id, household_id, priority, conditions, actions, origin) "
            "VALUES (%s, %s, %s, %s, %s, 'user')",
            (rule_id, env.hh.a, priority, conditions, actions),
        )
    return rule_id


# Rows whose automatic category differs from the seeded one, each for a known reason. The rest
# must match. The fixture's merchants were written with matching defaults, so this proves the
# pipeline, not its accuracy on real data.
EXPECTED: dict[str, tuple[str, str]] = {
    # Interest needs the loan's terms (M2.4): the whole payment is a debt payment until then.
    "t1101_rental_mtg": ("mortgage_principal", "wording:mortgage_payment"),
    "t1122_home_mtg": ("mortgage_principal", "wording:mortgage_payment"),
    "t1201_rental_mtg": ("mortgage_principal", "wording:mortgage_payment"),
    "t1122_car": ("loan_principal", "wording:loan_payment"),
    # An e-Transfer from outside says nothing about why: Review, or a rule.
    "t1101_rent": ("uncategorized", "wording:etransfer"),
    "t1201_rent": ("uncategorized", "wording:etransfer"),
    "t1114_client": ("uncategorized", "wording:etransfer"),
    "t1128_client": ("uncategorized", "wording:etransfer"),
    # One payee, several purposes: the merchant has no default.
    "t1101_rental_ptax": ("uncategorized", "no_match"),
    "t1115_home_ptax": ("uncategorized", "no_match"),
    "t1201_rental_ptax": ("uncategorized", "no_match"),
    "t1108_water": ("uncategorized", "no_match"),
    "t1208_water": ("uncategorized", "no_match"),
    "t1207_swim": ("uncategorized", "no_match"),
    # The family called this one a gift; only they can know.
    "t1206_bigbox": ("home_goods", "merchant:sys:fixture_bigbox_home"),
}


@pytest.mark.anyio
async def test_rivera_golden(env: Env) -> None:
    report = await run(env)
    got = current(env)
    differs = {}
    for t in DATA["transactions"]:
        row = got[uid("txn", t["key"])]
        seeded = {s["cat"] for s in t["splits"]} if "splits" in t else {t["cat"]}
        if seeded != {row[0]}:
            differs[t["key"]] = (row[0], row[2])
        assert row[3] == (row[0] == "uncategorized"), t["key"]  # Review gets only the unsorted
        if t["key"] not in EXPECTED:
            assert row[4] == t["kind"], t["key"]
    assert differs == EXPECTED
    assert links(env) == {
        (uid("txn", x["out"]), uid("txn", x["in"])): "linked" for x in DATA["transfer_links"]
    }
    assert (report.decided, report.changed, report.linked) == (126, 126, 11)


def _as_plaid(t: dict[str, Any]) -> TxnFact:
    """The seeded investment row as Plaid's activity call reports it, projected by our adapter.

    The amount has the sign Plaid gives a contribution that buys a fund in one step: positive,
    the same as money leaving. Our direction must come from the type."""
    came_in = Decimal(t["amt"]) > 0
    activity = {
        "investment_transaction_id": t["key"],
        "account_id": t["acct"],
        "amount": str(abs(Decimal(t["amt"]))),
        "iso_currency_code": "CAD",
        "date": t["date"].isoformat(),
        "name": t["desc"],
        "type": "buy" if came_in else "cash",
        "subtype": "contribution" if came_in else "withdrawal",
    }
    [fact] = plaid.project(RawItem("activity", t["key"], {"activity": activity}, NOW))
    assert isinstance(fact, TxnFact)  # never a balance, so net worth can't move
    return fact


@pytest.mark.anyio
async def test_rivera_golden_with_contributions_from_plaid(env: Env) -> None:
    investments = {a["key"] for a in DATA["accounts"] if a["kind"] in INVESTMENT_KINDS}
    rows = [t for t in DATA["transactions"] if t["acct"] in investments]
    assert len(rows) == 7
    await run(env)
    before = current(env), links(env)
    with psycopg.connect(env.urls.admin) as c, c.transaction():
        c.execute("DELETE FROM transfer_link WHERE household_id = %s", (env.hh.a,))
        c.execute("DELETE FROM txn_annotation WHERE household_id = %s", (env.hh.a,))
        c.execute("DELETE FROM txn_enrichment WHERE household_id = %s", (env.hh.a,))
        for t in rows:
            fact = _as_plaid(t)
            assert (str(fact.amount.to_decimal()), fact.posted_on) == (t["amt"], t["date"])
            c.execute(
                "INSERT INTO txn_enrichment (txn_id, household_id, provider_category, "
                "provider_confidence) VALUES (%s, %s, %s, %s)",
                (
                    uid("txn", t["key"]),
                    env.hh.a,
                    fact.provider_category,
                    fact.provider_confidence,
                ),
            )
    report = await run(env)
    assert report.linked == 11
    after = current(env), links(env)
    assert after[1] == before[1]
    assert {k: v[0] for k, v in after[0].items()} == {k: v[0] for k, v in before[0].items()}


@pytest.mark.anyio
async def test_a_grant_is_never_paired_with_a_payment(env: Env) -> None:
    day = date(2026, 5, 6)
    out = bank_row("nb_chequing", -50_000, day, "SUMMIT INVEST RESP CONTRIB")
    grant = bank_row(
        "summit_resp",
        50_000,
        day,
        "CESG",
        provider_category="INVESTMENT_GRANT",
        provider_confidence="VERY_HIGH",
    )
    await apply(env, out, grant)
    await run(env)
    assert not [pair for pair in links(env) if grant.txn_id in pair]


@pytest.mark.anyio
async def test_running_again_writes_nothing(env: Env) -> None:
    await run(env)
    seq = "SELECT sum(updated_seq) FROM txn WHERE household_id = %s"
    stamp = "SELECT max(updated_at) FROM txn_enrichment WHERE household_id = %s"
    before = (q(env, seq, (env.hh.a,)), q(env, stamp, (env.hh.a,)), current(env), links(env))
    again = await run(env)
    assert (again.changed, again.linked, again.suggested, again.broken) == (0, 0, 0, 0)
    after = (q(env, seq, (env.hh.a,)), q(env, stamp, (env.hh.a,)), current(env), links(env))
    assert after == before


@pytest.mark.anyio
async def test_the_other_household_is_untouched(env: Env) -> None:
    sql = (
        "SELECT (SELECT count(*) FROM txn_annotation WHERE household_id = %(b)s), "
        "(SELECT count(*) FROM txn_enrichment WHERE household_id = %(b)s), "
        "(SELECT sum(updated_seq) FROM txn WHERE household_id = %(b)s)"
    )
    with psycopg.connect(env.urls.admin) as c:
        before = c.execute(sql, {"b": env.hh.b}).fetchone()
        await run(env)
        assert c.execute(sql, {"b": env.hh.b}).fetchone() == before


@pytest.mark.anyio
async def test_a_persons_edit_survives_and_is_never_linked(env: Env) -> None:
    out_id = uid("txn", "t1116_to_hisa")
    edit(env, out_id, ("gifts", -100_000))
    await run(env)
    got = current(env)
    assert got[out_id][:2] == ("gifts", "person")
    assert got[out_id][5] == 1
    pair = (out_id, uid("txn", "t1116_to_hisa_in"))
    assert pair not in links(env)


@pytest.mark.anyio
async def test_a_late_second_side_pairs_with_the_first(env: Env) -> None:
    first = bank_row("nb_chequing", -77_701, date(2026, 10, 6), "TRANSFER TO HISA")
    await apply(env, first)
    await run(env, (date(2026, 10, 6), date(2026, 10, 6)))
    assert current(env)[first.txn_id][:2] == ("transfer", "wording")  # one-sided, still no spending
    second = bank_row("lc_savings", 77_701, date(2026, 10, 9), "DEPOSIT")
    await apply(env, second)
    report = await run(env, (date(2026, 10, 9), date(2026, 10, 9)))
    assert report.linked == 1
    got = current(env)
    assert got[first.txn_id][:2] == ("transfer", "transfer")  # outside the changed days
    assert got[second.txn_id][:2] == ("transfer", "transfer")


@pytest.mark.anyio
async def test_a_removed_side_breaks_the_link_and_frees_the_other(env: Env) -> None:
    out = bank_row("nb_chequing", -77_702, date(2026, 5, 6), "E-TRANSFER SENT")
    inn = bank_row("lc_savings", 77_702, date(2026, 5, 6), "TRANSFER FROM CHEQUING")
    await apply(env, out, inn)
    await run(env)
    assert links(env)[out.txn_id, inn.txn_id] == "linked"
    gone = await apply(env, removals=((inn.txn_id, inn.account_id, NOW),))
    assert (gone.txns_removed, gone.first_day) == (1, date(2026, 5, 6))
    report = await run(env, None)  # not even the changed days are needed to see it
    assert report.broken == 1
    assert links(env)[out.txn_id, inn.txn_id] == "broken"
    assert current(env)[out.txn_id][:4] == ("uncategorized", "none", "wording:etransfer", True)


@pytest.mark.anyio
async def test_a_changed_amount_keeps_splits_exact_and_breaks_the_link(env: Env) -> None:
    out = bank_row("nb_chequing", -77_703, date(2026, 5, 6), "TRANSFER TO HISA")
    inn = bank_row("lc_savings", 77_703, date(2026, 5, 6), "TRANSFER FROM CHEQUING")
    await apply(env, out, inn)
    await run(env)
    later = NOW + timedelta(hours=1)
    changed = bank_row(
        "nb_chequing",
        -80_000,
        date(2026, 5, 6),
        "TRANSFER TO HISA",
        txn_id=out.txn_id,
        external_id=out.external_id,
        observed_at=later,
    )
    assert (await apply(env, changed)).txns_updated == 1
    splits = "SELECT version, amount_minor FROM txn_split WHERE txn_id = %s ORDER BY version"
    assert q(env, splits, (out.txn_id,)) == [(1, -77_703), (2, -80_000)]  # both are kept
    engine = make_engine(env.urls.backup, pool_size=1)
    async with system_scope(make_session_factory(engine)) as session:
        assert await inv01_problems(session) == []  # the monthly drill looks at the current one
    await engine.dispose()
    report = await run(env, None)
    assert (report.broken, links(env)[out.txn_id, inn.txn_id]) == (2, "broken")


@pytest.mark.anyio
async def test_a_changed_amount_sends_a_persons_split_to_review(env: Env) -> None:
    row = bank_row("maplecard_visa", -10_000, date(2026, 5, 6), "SHOP")
    await apply(env, row)
    edit(env, row.txn_id, ("groceries", -3_000), ("gifts", -7_000))
    newer = {"txn_id": row.txn_id, "external_id": row.external_id}
    tip = bank_row(
        "maplecard_visa",
        -11_500,
        date(2026, 5, 6),
        "SHOP",
        observed_at=NOW + timedelta(hours=1),
        **newer,
    )
    await apply(env, tip)
    got = current(env)[row.txn_id]
    assert got[:4] == ("gifts", "person", "carried:split_amount_changed", True)
    [(note, tags)] = q(
        env,
        "SELECT note, tags FROM txn_annotation WHERE txn_id = %s AND version = 2",
        (row.txn_id,),
    )
    assert (note, tags) == ("mine", ["gift"])

    # `reproject` replays the older record too: it must not undo anything on the way.
    edit(env, row.txn_id, ("groceries", -1_500), ("gifts", -10_000), version=3)
    replay = await apply(env, row, tip)
    assert (replay.txns_unchanged, replay.first_day) == (2, None)
    versions = q(env, "SELECT max(version) FROM txn_annotation WHERE txn_id = %s", (row.txn_id,))
    assert versions == [(3,)]


@pytest.mark.anyio
async def test_edits_move_from_the_pending_row_to_the_posted_one(env: Env) -> None:
    pending = bank_row(
        "maplecard_visa",
        -5_000,
        None,
        "BISTRO",
        external_id="test-pend-1",
        authorized_at=datetime(2026, 5, 6, 12, tzinfo=UTC),
    )
    await apply(env, pending)
    edit(env, pending.txn_id, ("gifts", -5_000))
    posted = bank_row(
        "maplecard_visa", -6_000, date(2026, 5, 7), "BISTRO", pending_ref="test-pend-1"
    )
    assert (await apply(env, posted)).superseded == 1
    assert current(env)[posted.txn_id][:4] == ("gifts", "person", None, False)
    await run(env)
    assert current(env)[posted.txn_id][:2] == ("gifts", "person")


@pytest.mark.anyio
async def test_automatic_categories_are_not_carried_to_the_posted_row(env: Env) -> None:
    pending = bank_row(
        "maplecard_visa",
        -5_100,
        None,
        "BISTRO",
        external_id="test-pend-2",
        authorized_at=datetime(2026, 5, 6, 12, tzinfo=UTC),
    )
    await apply(env, pending)
    await run(env)
    assert current(env)[pending.txn_id][1] == "none"
    posted = bank_row(
        "maplecard_visa", -5_100, date(2026, 5, 7), "BISTRO", pending_ref="test-pend-2"
    )
    await apply(env, posted)
    assert posted.txn_id not in current(env)


@pytest.mark.anyio
async def test_provider_facts_are_stored_once_and_decide_when_confident(env: Env) -> None:
    facts = {
        "bank_description": "ZZQ 0042",
        "provider_merchant": "Quiet Corner",
        "provider_category": "FOOD_AND_DRINK_RESTAURANT",
        "provider_confidence": "VERY_HIGH",
    }
    day = date(2026, 5, 6)
    sure = bank_row("maplecard_visa", -2_000, day, "Quiet Corner", **facts)
    unsure = bank_row(
        "maplecard_visa",
        -2_100,
        day,
        "Quiet Corner",
        **{**facts, "provider_confidence": "LOW"},
    )
    unknown = bank_row(
        "maplecard_visa", -2_200, day, "Elsewhere", **{**facts, "provider_category": "NEW_CODE"}
    )
    first = await apply(env, sure, unsure, unknown)
    assert first.txns_enriched == 3
    again = await apply(env, sure, unsure, unknown)
    assert (again.txns_enriched, again.txns_unchanged, again.first_day) == (0, 3, None)
    await run(env)
    got = current(env)
    assert got[sure.txn_id][:4] == (
        "dining",
        "provider",
        "provider:FOOD_AND_DRINK_RESTAURANT",
        False,
    )
    assert got[unsure.txn_id][:2] == ("uncategorized", "none")
    [(key, name)] = q(
        env,
        "SELECT merchant_key, merchant_name FROM txn_enrichment WHERE txn_id = %s",
        (sure.txn_id,),
    )
    assert (key, name) == ("name:quiet corner", "Quiet Corner")
    async with household_scope(env.sessions, HouseholdId(env.hh.a)) as session:
        cov = await coverage(SqlClassifyStore(session))
    assert cov.steps["provider"] == 1
    assert cov.unmapped == {"NEW_CODE": 1}
    assert cov.linked == 11
    text = "\n".join(cov.lines())
    assert "NEW_CODE  1" in text
    assert "Quiet" not in text

    # A reprojection that adds these facts to rows already stored still tells the pipeline.
    bare = bank_row("maplecard_visa", -2_300, day, "Quiet Corner")
    await apply(env, bare)
    fuller = bank_row(
        "maplecard_visa",
        -2_300,
        day,
        "Quiet Corner",
        txn_id=bare.txn_id,
        external_id=bare.external_id,
        **facts,
    )
    late = await apply(env, fuller)
    assert (late.txns_enriched, late.first_day) == (1, day)


@pytest.mark.anyio
async def test_rules_run_in_order_and_broken_ones_are_skipped(env: Env) -> None:
    add_rule(env, 10, '{"merchant": "sys:fixture_fithub"}', '{"set_category": "no_such"}')
    good = add_rule(
        env,
        20,
        '{"merchant": "sys:fixture_fithub", "amount": {"min": "50.00", "max": "60.00"}}',
        '{"set_category": "health_fitness", "add_tags": ["shared"]}',
    )
    add_rule(env, 30, '{"merchant": "sys:fixture_fithub"}', '{"set_category": "gifts"}')
    report = await run(env)
    assert report.unusable_rules == 1
    row = current(env)[uid("txn", "t1110_fithub")]
    assert row[:4] == ("health_fitness", "rule", f"rule:{good}", False)
    [(hits, last)] = q(env, "SELECT hit_count, last_hit_at FROM rule WHERE id = %s", (good,))
    assert (hits, last) == (2, NOW)
    await run(env)
    assert q(env, "SELECT hit_count FROM rule WHERE id = %s", (good,)) == [(2,)]


@pytest.mark.anyio
async def test_two_possible_partners_are_only_suggested_until_one_goes(env: Env) -> None:
    day = date(2026, 5, 6)
    out = bank_row("nb_chequing", -77_704, day, "TRANSFER TO SAVINGS")
    here = bank_row("lc_savings", 77_704, day, "TRANSFER FROM CHEQUING")
    there = bank_row("nb_hisa", 77_704, day, "TRANSFER FROM CHEQUING")
    await apply(env, out, here, there)
    report = await run(env)
    assert report.suggested == 2
    got = current(env)
    assert all(got[x.txn_id][3] for x in (out, here, there))  # all in Review
    await apply(env, removals=((there.txn_id, there.account_id, NOW),))
    await run(env, (day, day))
    assert links(env)[out.txn_id, here.txn_id] == "linked"
    assert (out.txn_id, there.txn_id) not in links(env)  # a dead suggestion is no history
    got = current(env)
    assert not got[out.txn_id][3]
    assert not got[here.txn_id][3]


@pytest.mark.anyio
async def test_a_rejected_pair_is_never_linked_again(env: Env) -> None:
    pair = (uid("txn", "t1116_to_hisa"), uid("txn", "t1116_to_hisa_in"))
    with psycopg.connect(env.urls.admin) as c:
        c.execute(
            "INSERT INTO transfer_link (id, household_id, out_txn_id, in_txn_id, method, "
            "confidence, status, decided_by, decided_at) "
            "VALUES (%s, %s, %s, %s, 'user', 1, 'rejected', 'user:test', now())",
            (uuid.uuid4(), env.hh.a, *pair),
        )
    report = await run(env)
    assert report.linked == 10
    assert links(env)[pair] == "rejected"


@pytest.mark.anyio
async def test_manual_entry_reaches_the_job_through_the_outbox(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    ws = SqlWorkspace(env.sessions, None, {}, clock=Clock())  # type: ignore[arg-type]
    spec = manual.ManualTxn(
        account_id=uid("account", "nb_chequing"),
        posted_on=date(2026, 12, 11),
        amount=Money(-1_234, CAD),
        description="TEST LUNCH WITH SAM",
        kind="fee",
    )
    txn_id, _ = await entries.add_transaction(ws, env.hh.a, spec, actor="user:test")
    dispatcher_engine = make_engine(env.urls.dispatcher, pool_size=1)
    dispatcher = Dispatcher(
        app_sessions=env.sessions,
        dispatcher_sessions=make_session_factory(dispatcher_engine),
        registry=worker.REGISTRY,
    )
    await dispatcher.run_once()
    await dispatcher_engine.dispose()
    [(args, lock)] = q(
        env,
        "SELECT args, lock FROM procrastinate_jobs WHERE task_name = 'ledger:classify' "
        "AND args->>'household_id' = %s",
        (str(env.hh.a),),
    )
    assert args == {"household_id": str(env.hh.a), "start": "2026-12-11", "end": "2026-12-11"}
    assert lock == f"classify:{env.hh.a}"
    configure(WorkerResources(env.sessions, env.sessions, Clock()))  # type: ignore[arg-type]
    try:
        with caplog.at_level(logging.INFO):
            await ledger_tasks.classify(**args)
    finally:
        configure(None)
    row = current(env)[txn_id]
    assert row[:2] == ("uncategorized", "none")
    assert row[4] == "fee"  # what the person said it was, as nothing knows better
    assert "decided" in caplog.text
    assert "LUNCH" not in caplog.text

    # A correction supersedes the row and takes a person's edit along.
    edit(env, txn_id, ("dining", -1_234), version=2)
    fixed = await entries.correct_transaction(
        ws,
        env.hh.a,
        txn_id,
        manual.ManualTxn(spec.account_id, date(2026, 12, 10), Money(-1_300, CAD), "TEST LUNCH"),
        actor="user:test",
    )
    assert current(env)[fixed][:2] == ("dining", "person")
    [(payload,)] = q(
        env,
        "SELECT payload FROM outbox_event WHERE household_id = %s "
        "AND type = 'ledger.transactions_changed' ORDER BY id DESC LIMIT 1",
        (env.hh.a,),
    )
    assert (payload["from"], payload["to"]) == ("2026-12-10", "2026-12-11")


@pytest.mark.anyio
async def test_deciding_a_duplicate_reclassifies_and_keeps_edits(env: Env) -> None:
    day = date(2026, 5, 6)
    first = bank_row("maplecard_visa", -4_400, day, "BOOKS")
    second = bank_row("maplecard_visa", -4_400, day, "BOOKS")
    await apply(env, first)
    held = await apply(env, second)
    [(review, newer, older)] = q(
        env,
        "SELECT id, txn_id, duplicate_of_txn_id FROM txn_duplicate_review WHERE household_id = %s",
        (env.hh.a,),
    )
    assert held.suspected_duplicates == 1
    await run(env)
    assert newer not in current(env)  # a held row does not count yet
    edit(env, newer, ("gifts", -4_400))
    ws = SqlWorkspace(env.sessions, None, {}, clock=Clock())  # type: ignore[arg-type]
    await health.decide_duplicate(ws, env.hh.a, review, confirm=True, actor="user:test")
    assert current(env)[older][:2] == ("gifts", "person")
    events = q(
        env,
        "SELECT payload->>'from' FROM outbox_event WHERE household_id = %s "
        "AND type = 'ledger.transactions_changed'",
        (env.hh.a,),
    )
    assert events == [("2026-05-06",)]


def test_cli_queues_classification_and_prints_counts(
    loaded: tuple[Urls, Households],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    urls, hh = loaded
    monkeypatch.setenv("DG_DATABASE_URL", urls.app)
    where = ["--household", str(hh.b)]
    assert cli.main(["ledger", "classify", *where, "--all"]) == 0
    assert "classification queued" in capsys.readouterr().out
    assert cli.main(["ledger", "classify", *where, "--all"]) == 0
    assert "already queued" in capsys.readouterr().out
    assert cli.main(["ledger", "classify", *where]) == 0  # other days: its own job
    assert "classification queued" in capsys.readouterr().out
    assert cli.main(["ledger", "coverage", *where]) == 0
    out = capsys.readouterr().out
    assert "transactions         126" in out
    assert "person" in out
