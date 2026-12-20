"""Process wiring for connectivity (docs/specs/M1.1.md §3.1-§3.4, §6).

Builds the SQL `Workspace` the connectivity services run on, the adapter registry, the
key-encryption key and the dg_cred credential store. Lives in `entrypoints/` because it joins
several contexts' infrastructure (connectivity, ledger, platform) and because only process
wiring may open the dg_cred pool (tests/architecture/test_auth_role_confinement.py).
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.connectivity.application.ports import Ids
from dollarguru.contexts.connectivity.domain.adapter import SourceAdapter
from dollarguru.contexts.connectivity.infrastructure.credentials import CredentialStore
from dollarguru.contexts.connectivity.infrastructure.fixture_adapter import FixtureAdapter
from dollarguru.contexts.connectivity.infrastructure.jobs import SqlConnectivityJobs
from dollarguru.contexts.connectivity.infrastructure.store import SqlConnectivityStore
from dollarguru.contexts.ledger.infrastructure.store import SqlLedgerStore
from dollarguru.contexts.platform.application.keys import HouseholdKeys, Kek, KeyCache
from dollarguru.contexts.platform.infrastructure.audit_store import SqlAuditStore
from dollarguru.contexts.platform.infrastructure.fx_store import SqlFxReadStore
from dollarguru.contexts.platform.infrastructure.jobs import SqlJobQueue
from dollarguru.contexts.platform.infrastructure.key_store import SqlDataKeyStore
from dollarguru.core.clock import Clock, SystemClock
from dollarguru.core.ids import HouseholdId, SystemIdGenerator
from dollarguru.core.secrets import SecretError
from dollarguru.db.engine import SessionFactory
from dollarguru.db.session import household_scope
from dollarguru.secretstore import from_env as secret_store_from_env

REPO = Path(__file__).resolve().parents[4]
RIVERA = REPO / "seed" / "rivera_household.yaml"
DEV_ENVS = frozenset({"dev", "test"})


class _SqlTx:
    """The stores of one household transaction."""

    def __init__(self, session: AsyncSession, ws: SqlWorkspace) -> None:
        self._session = session
        self._ws = ws
        self.store = SqlConnectivityStore(session)
        self.ledger = SqlLedgerStore(session)
        self.fx = SqlFxReadStore(session)
        self.audit = SqlAuditStore(session)
        self.jobs = SqlConnectivityJobs(session, SqlJobQueue(session))

    @property
    def keys(self) -> HouseholdKeys:
        return self._ws.keys_for(self._session)


@dataclass(slots=True)
class SqlWorkspace:
    """Household transactions for the connectivity services.

    The worker holds the key-encryption key (it decrypts raw records and credentials). The API
    process gets `kek=None`: it never decrypts anything, so a compromised API holds no key.
    """

    sessions: SessionFactory  # dg_app
    kek: Kek | None
    adapters: Mapping[str, SourceAdapter]
    clock: Clock = field(default_factory=SystemClock)
    ids: Ids = field(default_factory=SystemIdGenerator)
    cache: KeyCache | None = None

    def __post_init__(self) -> None:
        if self.cache is None:
            self.cache = KeyCache(self.clock)

    def keys_for(self, session: AsyncSession) -> HouseholdKeys:
        if self.kek is None or self.cache is None:
            raise SecretError("this process holds no key-encryption key")
        return HouseholdKeys(SqlDataKeyStore(session), self.kek, self.cache)

    @asynccontextmanager
    async def tx(self, household_id: UUID) -> AsyncIterator[_SqlTx]:
        async with household_scope(self.sessions, HouseholdId(household_id)) as session:
            yield _SqlTx(session, self)

    def adapter(self, kind: str) -> SourceAdapter | None:
        return self.adapters.get(kind)

    def on(self, session: AsyncSession, household_id: UUID) -> BoundWorkspace:
        """The same services inside a request's own transaction (idempotency, one commit)."""
        return BoundWorkspace(self, session, household_id)


@dataclass(slots=True)
class BoundWorkspace:
    parent: SqlWorkspace
    session: AsyncSession
    household_id: UUID

    @property
    def clock(self) -> Clock:
        return self.parent.clock

    @property
    def ids(self) -> Ids:
        return self.parent.ids

    @asynccontextmanager
    async def tx(self, household_id: UUID) -> AsyncIterator[_SqlTx]:
        if household_id != self.household_id:
            raise PermissionError("a bound workspace serves its own household only")
        yield _SqlTx(self.session, self.parent)

    def adapter(self, kind: str) -> SourceAdapter | None:
        return self.parent.adapter(kind)


def load_kek(env: Mapping[str, str] | None = None) -> Kek:
    """kek_v<N> from the SecretStore; in dev and test only, DG_KEK_V1_FILE may name a file."""
    env = os.environ if env is None else env
    store = secret_store_from_env()
    if store is not None and store.has("kek_v1"):
        return Kek.from_store(store)
    path = env.get("DG_KEK_V1_FILE")
    if path and env.get("DG_ENV") in DEV_ENVS:
        return Kek.from_base64(Path(path).read_text())
    raise SecretError("kek_v1 is not available (vault or, in dev, DG_KEK_V1_FILE)")


def rivera_data() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(RIVERA.read_text())
    return data


def build_adapters(env: Mapping[str, str] | None = None) -> dict[str, SourceAdapter]:
    """Adapters by connection.adapter value.

    M1.1 ships no production adapter (Plaid is M1.3, files M1.2). The fixture adapter is
    registered only in dev and test; DG_ADAPTER_OVERRIDES (`plaid:fixture,flinks:fixture`)
    lets Rivera's seeded connections sync from it there, and is refused anywhere else.
    """
    env = os.environ if env is None else env
    dev = env.get("DG_ENV") in DEV_ENVS
    overrides = env.get("DG_ADAPTER_OVERRIDES", "").strip()
    if overrides and not dev:
        raise RuntimeError("DG_ADAPTER_OVERRIDES is only allowed when DG_ENV is dev or test")
    adapters: dict[str, SourceAdapter] = {}
    if not dev:
        return adapters
    fixture = FixtureAdapter(rivera_data())
    adapters["fixture"] = fixture
    for pair in filter(None, (p.strip() for p in overrides.split(","))):
        kind, _, target = pair.partition(":")
        if target != "fixture":
            raise RuntimeError(f"DG_ADAPTER_OVERRIDES: only ':fixture' targets exist, not {pair!r}")
        adapters[kind] = fixture
    return adapters


def credential_store(cred_sessions: SessionFactory, ws: SqlWorkspace) -> CredentialStore:
    return CredentialStore(cred_sessions, ws.keys_for)
