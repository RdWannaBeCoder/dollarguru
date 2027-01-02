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
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.connectivity.application import imports
from dollarguru.contexts.connectivity.application.import_ports import (
    IntakeOpenerLike,
    WorkerTools,
)
from dollarguru.contexts.connectivity.application.ports import Ids
from dollarguru.contexts.connectivity.domain.adapter import FetchPage, SourceAdapter
from dollarguru.contexts.connectivity.infrastructure.credentials import CredentialStore
from dollarguru.contexts.connectivity.infrastructure.file_adapter import FileAdapter
from dollarguru.contexts.connectivity.infrastructure.fixture_adapter import FixtureAdapter
from dollarguru.contexts.connectivity.infrastructure.import_store import (
    FileIntakeStore,
    SqlImportStore,
)
from dollarguru.contexts.connectivity.infrastructure.jobs import SqlConnectivityJobs
from dollarguru.contexts.connectivity.infrastructure.link_store import SqlLinkStore
from dollarguru.contexts.connectivity.infrastructure.parse_sandbox import SandboxParser
from dollarguru.contexts.connectivity.infrastructure.plaid.adapter import PlaidAdapter
from dollarguru.contexts.connectivity.infrastructure.plaid.gateway import (
    Gateway,
    PlaidEnv,
    PlaidGateway,
    PlaidSettings,
)
from dollarguru.contexts.connectivity.infrastructure.plaid.linker import PlaidLinker
from dollarguru.contexts.connectivity.infrastructure.store import SqlConnectivityStore
from dollarguru.contexts.documents.application.extraction import LlmSettings
from dollarguru.contexts.documents.infrastructure.claude_reader import ClaudeStatementReader
from dollarguru.contexts.documents.infrastructure.store import SqlDocumentStore
from dollarguru.contexts.ledger.infrastructure.store import SqlLedgerStore
from dollarguru.contexts.platform.application.keys import (
    HouseholdKeys,
    IntakeOpener,
    Kek,
    KeyCache,
)
from dollarguru.contexts.platform.infrastructure.audit_store import SqlAuditStore
from dollarguru.contexts.platform.infrastructure.blobs import FileBlobStore
from dollarguru.contexts.platform.infrastructure.fx_store import SqlFxReadStore
from dollarguru.contexts.platform.infrastructure.jobs import SqlJobQueue
from dollarguru.contexts.platform.infrastructure.key_store import SqlDataKeyStore
from dollarguru.core.clock import Clock, SystemClock
from dollarguru.core.ids import HouseholdId, SystemIdGenerator, UserId
from dollarguru.core.secrets import SecretError
from dollarguru.db.engine import SessionFactory
from dollarguru.db.session import household_scope, job_scope, system_scope
from dollarguru.secretstore import from_env as secret_store_from_env

REPO = Path(__file__).resolve().parents[4]
RIVERA = REPO / "seed" / "rivera_household.yaml"
DEV_ENVS = frozenset({"dev", "test"})


def blobs_dir(env: Mapping[str, str] | None = None) -> Path:
    """The encrypted blob volume (M0.6 `blobs`), shared by the API and the worker."""
    env = os.environ if env is None else env
    return Path(env.get("DG_BLOBS_DIR", "/blobs"))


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
        self.imports = SqlImportStore(session)
        self.documents = SqlDocumentStore(session)
        self.linking = SqlLinkStore(session)

    @property
    def keys(self) -> HouseholdKeys:
        return self._ws.keys_for(self._session)


@dataclass(slots=True)
class SqlWorkspace:
    """Household transactions for the connectivity services.

    The worker holds the key-encryption key (it decrypts raw records and credentials). The API
    process gets `kek=None`: it never decrypts anything, so a compromised API holds no key.

    `jobs=True` (worker and command line) sees the whole household. Without it, and without
    `as_user`, the workspace opens no transaction of its own: the API works `on` its request's
    session, which names the person (M1.12 §3.2).
    """

    sessions: SessionFactory  # dg_app
    kek: Kek | None
    adapters: Mapping[str, SourceAdapter]
    clock: Clock = field(default_factory=SystemClock)
    ids: Ids = field(default_factory=SystemIdGenerator)
    cache: KeyCache | None = None
    blobs_root: Path = field(default_factory=blobs_dir)
    jobs: bool = False
    user_id: UUID | None = None

    def __post_init__(self) -> None:
        if self.cache is None:
            self.cache = KeyCache(self.clock)

    @property
    def intake(self) -> FileIntakeStore:
        return FileIntakeStore(self.blobs_root)

    @property
    def blobs(self) -> FileBlobStore:
        return FileBlobStore(self.blobs_root)

    def keys_for(self, session: AsyncSession) -> HouseholdKeys:
        if self.kek is None or self.cache is None:
            raise SecretError("this process holds no key-encryption key")
        return HouseholdKeys(SqlDataKeyStore(session), self.kek, self.cache)

    @asynccontextmanager
    async def tx(self, household_id: UUID) -> AsyncIterator[_SqlTx]:
        if self.user_id is not None:
            scope = household_scope(
                self.sessions, HouseholdId(household_id), user_id=UserId(self.user_id)
            )
        elif self.jobs:
            scope = job_scope(self.sessions, HouseholdId(household_id))
        else:
            raise PermissionError("only a background job sees a household without a person")
        async with scope as session:
            yield _SqlTx(session, self)

    def as_user(self, user_id: UUID) -> SqlWorkspace:
        """The same workspace with one person's view, for a job that answers that person."""
        return replace(self, user_id=user_id)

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

    @property
    def intake(self) -> FileIntakeStore:
        return self.parent.intake

    @property
    def blobs(self) -> FileBlobStore:
        return self.parent.blobs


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


def plaid_env(env: Mapping[str, str] | None = None) -> PlaidEnv:
    """DG_PLAID_ENV: `sandbox` in dev and test, `production` in prod; never crossed.

    CLAUDE.md: never point dev at real provider credentials, and prod never talks to Sandbox.
    """
    env = os.environ if env is None else env
    dev = env.get("DG_ENV") in DEV_ENVS
    value = env.get("DG_PLAID_ENV") or ("sandbox" if dev else "production")
    chosen = PlaidEnv(value)
    if dev and chosen is PlaidEnv.PRODUCTION:
        raise RuntimeError("DG_PLAID_ENV=production is refused when DG_ENV is dev or test")
    if not dev and chosen is PlaidEnv.SANDBOX:
        raise RuntimeError("DG_PLAID_ENV=sandbox is refused outside dev and test")
    return chosen


def plaid_gateway(env: Mapping[str, str] | None = None) -> PlaidGateway | None:
    """Worker only: the gateway holds Plaid's secret (M1.3 Q3). None when not configured."""
    store = secret_store_from_env()
    if store is None or not (store.has("plaid_client_id") and store.has("plaid_secret")):
        return None
    settings = PlaidSettings(
        plaid_env(env), store.get("plaid_client_id"), store.get("plaid_secret")
    )
    return PlaidGateway(settings)


def plaid_linker(gateway: Gateway | None) -> PlaidLinker | None:
    return None if gateway is None else PlaidLinker(gateway)


def build_adapters(
    env: Mapping[str, str] | None = None, *, plaid: Gateway | None = None
) -> dict[str, SourceAdapter]:
    """Adapters by connection.adapter value.

    `file` (statement imports, M1.2) is registered everywhere; the worker binds its batch
    source. `plaid` is registered everywhere too: the API process gets it without a gateway
    (repair advice and refresh limits only), the worker with one. The fixture adapter is
    registered only in dev and test; DG_ADAPTER_OVERRIDES (`plaid:fixture,flinks:fixture`) lets
    Rivera's seeded connections sync from it there, and is refused anywhere else.
    """
    env = os.environ if env is None else env
    dev = env.get("DG_ENV") in DEV_ENVS
    overrides = env.get("DG_ADAPTER_OVERRIDES", "").strip()
    if overrides and not dev:
        raise RuntimeError("DG_ADAPTER_OVERRIDES is only allowed when DG_ENV is dev or test")
    adapters: dict[str, SourceAdapter] = {"file": FileAdapter(), "plaid": PlaidAdapter(plaid)}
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


# ------------------------------------------------------------------ statement imports (M1.2)


def bind_file_source(ws: SqlWorkspace) -> None:
    """Give the `file` adapter its batch source (worker only: it decrypts)."""
    adapter = ws.adapters.get("file")
    if isinstance(adapter, FileAdapter):

        async def source(
            household_id: UUID, connection_id: UUID, after_seq: int
        ) -> list[FetchPage]:
            return await imports.read_batches(ws, household_id, connection_id, after_seq)

        adapter.source = source


def llm_settings(env: Mapping[str, str] | None = None) -> LlmSettings:
    """DG_LLM_MODEL / DG_LLM_EFFORT / DG_LLM_MONTHLY_CAP_USD override the defaults (§3.8)."""
    env = os.environ if env is None else env
    base = LlmSettings()
    cap = env.get("DG_LLM_MONTHLY_CAP_USD")
    return LlmSettings(
        model=env.get("DG_LLM_MODEL") or base.model,
        effort=env.get("DG_LLM_EFFORT") or base.effort,
        monthly_cap_micros=int(Decimal(cap) * 1_000_000) if cap else base.monthly_cap_micros,
    )


def claude_enabled() -> bool:
    store = secret_store_from_env()
    return store is not None and store.has("anthropic_api_key")


def worker_tools(kek: Kek) -> WorkerTools:
    settings = llm_settings()
    store = secret_store_from_env()
    reader = None
    if store is not None and store.has("anthropic_api_key"):
        reader = ClaudeStatementReader(store.get("anthropic_api_key"), settings)
    return WorkerTools(IntakeOpener(kek), SandboxParser(), reader, settings)


async def publish_plaid_ready(
    sessions: SessionFactory, gateway: PlaidGateway | None, at: datetime
) -> None:
    """Tell the API whether this worker can link Plaid in its environment (it holds no keys)."""
    env = gateway.env if gateway is not None else plaid_env()
    async with system_scope(sessions) as session:
        await SqlLinkStore(session).set_worker_ready(
            "plaid", env.value, at if gateway is not None else None
        )


async def publish_intake_key(sessions: SessionFactory, opener: IntakeOpenerLike) -> None:
    """The API seals uploads to this key; publishing is idempotent per version."""
    async with system_scope(sessions) as session:
        await SqlImportStore(session).publish_intake_key(opener.version, opener.public_key)
