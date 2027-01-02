"""What happens to the accounts and bank logins of someone who leaves (docs/specs/M1.12.md §4.3)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

import psycopg
import pytest
from alembic import command

from dollarguru.contexts.ledger.infrastructure.classify_store import SqlClassifyStore
from dollarguru.contexts.platform.infrastructure.dispatcher import Dispatcher
from dollarguru.core.ids import HouseholdId
from dollarguru.db.engine import make_engine, make_session_factory
from dollarguru.db.session import job_scope
from dollarguru.entrypoints import connectivity_tasks, worker
from dollarguru.entrypoints.connectivity import SqlWorkspace, build_adapters
from support.db import Households, Urls, alembic_config, one, scoped
from support.ledger_app import ledger_app
from support.privacy import set_level, users

SEEN = "SELECT id FROM account WHERE id = ANY (%s)"


@dataclass
class Env:
    urls: Urls
    hh: uuid.UUID
    alex: uuid.UUID
    sam: uuid.UUID
    sams: dict[str, uuid.UUID]  # Sam's own accounts, by the level they are set to
    joint: uuid.UUID

    def admin(self, sql: str, *params: object) -> list[tuple[Any, ...]]:
        with psycopg.connect(self.urls.admin) as c:
            c.execute("SELECT set_config('app.household_id', %s, false)", (str(self.hh),))
            found = c.execute(sql, params)  # type: ignore[arg-type]
            return found.fetchall() if found.description else []

    def seen(self, user: uuid.UUID) -> set[uuid.UUID]:
        with scoped(self.urls.app, self.hh, user) as c:
            return {r[0] for r in c.execute(SEEN, ([*self.sams.values(), self.joint],)).fetchall()}

    def level(self, account: uuid.UUID) -> str:
        return str(self.admin("SELECT visibility::text FROM account WHERE id = %s", account)[0][0])

    def leave(self) -> None:
        with scoped(self.urls.app, self.hh, self.alex) as c:
            c.execute("SELECT * FROM app_end_membership(%s, now())", (self.sam,))


@pytest.fixture
def env(
    fresh_db_factory: Callable[[], Urls], household_loader: Callable[[Urls], Households]
) -> Env:
    urls = fresh_db_factory()
    command.upgrade(alembic_config(urls.owner), "head")
    hh = household_loader(urls).a
    alex, sam = users(urls.admin, hh)
    made = Env(urls, hh, alex, sam, {}, uuid.UUID(int=0))
    own = made.admin(
        "SELECT o.account_id FROM account_ownership o JOIN person p ON p.id = o.person_id "
        "WHERE p.user_id = %s AND o.share_bps = 10000 ORDER BY o.account_id LIMIT 3", sam,
    )  # fmt: skip
    made.sams = dict(zip(("private", "balance_only", "shared"), (r[0] for r in own), strict=True))
    for level, account in made.sams.items():
        set_level(urls, hh, sam, account, level)
    [(made.joint,)] = made.admin(
        "SELECT a.account_id FROM account_ownership a JOIN person p ON p.id = a.person_id "
        "AND p.user_id = %s JOIN account_ownership b ON b.account_id = a.account_id "
        "JOIN person q ON q.id = b.person_id AND q.user_id = %s ORDER BY a.account_id LIMIT 1",
        alex, sam,
    )  # fmt: skip
    set_level(urls, hh, sam, made.joint, "private")
    return made


def test_own_accounts_are_sealed_and_joint_ones_stay(env: Env) -> None:
    sams = env.sams
    assert env.seen(env.alex) == {sams["balance_only"], sams["shared"], env.joint}
    epoch = env.admin("SELECT sharing_epoch FROM household WHERE id = %s", env.hh)
    env.leave()
    assert env.seen(env.alex) == {sams["shared"], env.joint}
    assert env.admin("SELECT sharing_epoch FROM household WHERE id = %s", env.hh) > epoch
    with scoped(env.urls.app, env.hh, env.alex) as c:
        hidden = [sams["private"], sams["balance_only"]]
        for table in ("balance_observation", "txn", "account_ownership", "provider_account_link"):
            n = one(c, f"SELECT count(*) FROM {table} WHERE account_id = ANY (%s)", (hidden,))
            assert n == 0, table

    # Who stays decides about the joint account now; it didn't open by itself.
    assert env.level(env.joint) == "private"
    set_level(env.urls, env.hh, env.alex, env.joint, "shared")
    assert env.level(env.joint) == "shared"
    alexs = env.admin("SELECT id FROM person WHERE user_id = %s", env.alex)[0][0]
    with ledger_app(env.urls, Households(env.hh, uuid.uuid4())) as alex:
        owners = [{"person_id": str(alexs), "share_bps": 10000}]
        alex.send("PUT", f"/v1/accounts/{env.joint}/owners", {"owners": owners})
        # A sealed account is not found, whatever is tried.
        private = env.sams["private"]
        alex.send("PUT", f"/v1/accounts/{private}/owners", {"owners": owners}, 404)
    assert env.seen(env.alex) == {sams["shared"], env.joint}


def test_the_same_sign_in_opens_them_again(env: Env) -> None:
    env.leave()
    env.admin(
        "INSERT INTO membership (user_id, household_id, role) VALUES (%s, %s, 'adult')",
        env.sam, env.hh,
    )  # fmt: skip
    env.admin("UPDATE person SET left_at = NULL WHERE user_id = %s", env.sam)
    assert env.seen(env.sam) >= set(env.sams.values())
    assert env.sams["private"] not in env.seen(env.alex)


def test_their_bank_logins_stop_and_credentials_are_forgotten(env: Env) -> None:
    """Also one nobody else can see."""
    person = env.admin("SELECT id FROM person WHERE user_id = %s", env.sam)[0][0]
    conn = env.admin(
        "UPDATE connection SET person_id = %s WHERE id = (SELECT min(id::text)::uuid "
        "FROM connection WHERE household_id = %s AND adapter = 'plaid') RETURNING id",
        person, env.hh,
    )[0][0]  # fmt: skip
    others = env.admin(
        "SELECT count(*) FROM connection WHERE id <> %s AND status = 'disabled'", conn
    )
    env.leave()
    env.admin(
        "INSERT INTO outbox_event (household_id, aggregate, type, payload) VALUES (%s, "
        "'household', 'MemberLeft', jsonb_build_object('person_id', %s::text))", env.hh, person,
    )  # fmt: skip

    async def go() -> None:
        app, other = make_engine(env.urls.app), make_engine(env.urls.dispatcher, pool_size=1)
        sessions = make_session_factory(app)
        try:
            await Dispatcher(
                app_sessions=sessions,
                dispatcher_sessions=make_session_factory(other),
                registry=worker.REGISTRY,
            ).run_once()
            [(args,)] = env.admin(
                "SELECT args FROM procrastinate_jobs "
                "WHERE task_name = 'connectivity:disconnect_member'"
            )
            ws = SqlWorkspace(sessions, None, build_adapters({}), jobs=True)
            connectivity_tasks.configure(
                connectivity_tasks.ConnectivityRuntime(ws, cast("Any", None), None)
            )
            await connectivity_tasks.disconnect_member(**args)
        finally:
            connectivity_tasks.configure(None)
            await app.dispose()
            await other.dispose()

    asyncio.run(go())
    assert env.admin("SELECT status::text, next_sync_at FROM connection WHERE id = %s", conn) == [
        ("disabled", None)
    ]
    assert env.admin(
        "SELECT args->>'connection_id' FROM procrastinate_jobs "
        "WHERE task_name = 'connectivity:forget_credential'"
    ) == [(str(conn),)]
    assert (
        env.admin("SELECT count(*) FROM connection WHERE id <> %s AND status = 'disabled'", conn)
        == others
    )


def test_claude_is_asked_about_nothing_that_was_theirs_alone(env: Env) -> None:
    """And someone who left, and can't answer any more, doesn't hold up the others."""

    async def asked_about() -> frozenset[uuid.UUID]:
        engine = make_engine(env.urls.app)
        try:
            async with job_scope(make_session_factory(engine), HouseholdId(env.hh)) as session:
                return (await SqlClassifyStore(session).suggestions()).accounts
        finally:
            await engine.dispose()

    env.admin(
        "INSERT INTO consent (id, household_id, person_id, kind, granted_at) SELECT "
        "gen_random_uuid(), household_id, id, 'llm_categorization', now() FROM person "
        "WHERE user_id = %s", env.alex,
    )  # fmt: skip
    assert env.joint not in asyncio.run(asked_about())  # Sam didn't agree
    env.leave()
    after = asyncio.run(asked_about())
    assert env.joint in after
    assert not after & set(env.sams.values())


def test_undoing_the_migration_is_refused_while_accounts_are_sealed(env: Env) -> None:
    env.leave()
    with pytest.raises(Exception, match="sealed"):
        command.downgrade(alembic_config(env.urls.owner), "0016_sharing")
    assert env.sams["private"] not in env.seen(env.alex)
