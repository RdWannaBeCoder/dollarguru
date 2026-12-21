"""Static checks on the production host configuration (docs/specs/M0.6.md §7, config lint).

Docker itself (`docker compose config`, the real stack) is exercised by the CI `stack` job; these
tests keep the security properties of the files from drifting without needing Docker.
"""

from __future__ import annotations

import json
import plistlib
import re
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[4]
INFRA = ROOT / "infra"


def _load(path: Path) -> dict[str, Any]:
    return cast(dict[str, Any], yaml.safe_load(path.read_text(encoding="utf-8")))


PROD = _load(INFRA / "compose.prod.yaml")
DRILL = _load(INFRA / "compose.drill.yaml")
MANIFEST = _load(INFRA / "secrets-manifest.yaml")["services"]

# Database roles each service connects as (spec §4.2); the vault manifest must give no more.
ROLES_BY_SERVICE = {
    "postgres": {"postgres", "dg_owner", "dg_app", "dg_dispatcher", "dg_auth", "dg_fx",
                 "dg_queue", "dg_backup", "dg_ops", "dg_jobctl", "dg_cred", "dg_sched",
                 "dg_compact"},
    "migrate": {"dg_owner"},
    "api": {"dg_app", "dg_auth", "dg_ops", "dg_jobctl"},
    "worker": {"dg_app", "dg_fx", "dg_queue", "dg_auth", "dg_cred", "dg_sched", "dg_compact"},
    "dispatcher": {"dg_app", "dg_dispatcher"},
    "ops": {"dg_backup", "dg_app"},
    "tailscale": set[str](),
}  # fmt: skip
APP_SERVICES = ("migrate", "api", "worker", "dispatcher", "ops")


def test_no_prod_or_drill_service_publishes_a_host_port() -> None:
    for compose in (PROD, DRILL):
        for name, svc in compose["services"].items():
            assert "ports" not in svc, name
            assert svc.get("network_mode") != "host", name


@pytest.mark.parametrize("name", APP_SERVICES)
def test_app_services_are_locked_down(name: str) -> None:
    svc = PROD["services"][name]
    assert svc["read_only"] is True
    assert svc["cap_drop"] == ["ALL"]
    assert "cap_add" not in svc
    assert "no-new-privileges:true" in svc["security_opt"]
    assert str(svc.get("user", "10001")).startswith("10001") or "user" not in svc


def test_only_the_vault_and_postgres_get_capabilities() -> None:
    with_caps = {n for n, s in PROD["services"].items() if s.get("cap_add")}
    assert with_caps == {"vault", "postgres"}
    assert PROD["services"]["vault"]["network_mode"] == "none"
    assert DRILL["services"]["vault"]["network_mode"] == "none"


def test_secrets_volume_is_ram_only() -> None:
    for compose in (PROD, DRILL):
        vol = compose["volumes"]["dg-secrets"]
        assert vol["driver_opts"]["type"] == "tmpfs"


def test_each_service_mounts_only_its_own_secrets_folder() -> None:
    for name, svc in PROD["services"].items():
        for mount in svc.get("volumes", []):
            if isinstance(mount, dict) and mount.get("source") == "dg-secrets":
                assert mount["read_only"] is True
                assert mount["volume"]["subpath"] == name
    # Only the vault holder sees the whole volume.
    whole = [
        n for n, s in PROD["services"].items()
        if any(isinstance(m, str) and m.startswith("dg-secrets:") for m in s.get("volumes", []))
    ]  # fmt: skip
    assert whole == ["vault"]


def test_drill_has_no_egress() -> None:
    assert DRILL["networks"] == {"drill": {"internal": True}}
    for name, svc in DRILL["services"].items():
        assert svc.get("networks", ["drill"]) == ["drill"] or name == "vault"
    assert set(DRILL["services"]) == {"vault", "postgres", "migrate", "ops"}


def test_database_network_is_internal() -> None:
    assert PROD["networks"]["db"] == {"internal": True}
    assert PROD["networks"]["edge"]["internal"] is True


def test_one_postgres_image_with_the_18_plus_data_mount() -> None:
    # Dev, prod, drill and the integration tests run the same digest-pinned Postgres, so a
    # backup made in prod is drilled and tested on the version that made it. From the 18 image
    # on, data lives in /var/lib/postgresql/<major>/docker and the entrypoint refuses a volume
    # mounted at /var/lib/postgresql/data, so the volume goes on /var/lib/postgresql.
    dev = _load(INFRA / "compose.yaml")
    services = [
        dev["services"]["postgres"],
        PROD["services"]["postgres"],
        DRILL["services"]["postgres"],
    ]
    images = {svc["image"] for svc in services}
    conftest = (ROOT / "backend/tests/integration/conftest.py").read_text(encoding="utf-8")
    match = re.search(r'^IMAGE = "([^"]+)"', conftest, re.MULTILINE)
    assert match is not None
    images.add(match.group(1))
    assert len(images) == 1, images
    assert re.fullmatch(r"postgres:\d+@sha256:[0-9a-f]{64}", images.pop())
    for svc in services:
        assert "pgdata:/var/lib/postgresql" in svc["volumes"]


def _password_roles(names: list[str]) -> set[str]:
    return {n.removesuffix("_password") for n in names if n.endswith("_password")}


@pytest.mark.parametrize("service", sorted(ROLES_BY_SERVICE))
def test_manifest_gives_each_service_only_the_roles_it_uses(service: str) -> None:
    entry = MANIFEST[service]
    names = entry.get("secrets", []) + entry.get("optional", [])
    roles = _password_roles(names) - {"restic"}
    assert roles == ROLES_BY_SERVICE[service]


def _mounts_secrets(svc: dict[str, Any]) -> bool:
    return any(
        isinstance(m, dict) and cast(dict[str, Any], m).get("source") == "dg-secrets"
        for m in svc.get("volumes", [])
    )


def test_manifest_covers_exactly_the_services_that_mount_secrets() -> None:
    mounting = {n for n, s in PROD["services"].items() if _mounts_secrets(s)}
    assert mounting == set(MANIFEST)


def test_tailscale_serve_never_uses_funnel() -> None:
    serve = json.loads((INFRA / "tailscale" / "serve.json").read_text(encoding="utf-8"))
    assert not any(serve.get("AllowFunnel", {}).values())
    assert serve["TCP"] == {"443": {"HTTPS": True}}


PROFILE_KEYS = {"DG_DEPLOY_MODE", "DG_HOST_NAME", "DG_DATA_DIR", "DG_BACKUP_DIR", "TZ"}
SECRETISH = re.compile(r"(PASSWORD|SECRET|TOKEN|KEY)", re.IGNORECASE)


@pytest.mark.parametrize("profile", sorted((INFRA / "hosts").glob("*.env")), ids=lambda p: p.name)
def test_host_profiles_have_the_required_keys_and_no_secrets(profile: Path) -> None:
    keys: dict[str, str] = {}
    for raw in profile.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, _, value = line.partition("=")
        assert re.fullmatch(r"[A-Z][A-Z0-9_]*", key), line
        assert " " not in value, f"quote-free values only: {line}"
        keys[key] = value
    assert keys.keys() >= PROFILE_KEYS
    assert keys["DG_DEPLOY_MODE"] == "local"
    assert not [k for k in keys if SECRETISH.search(k)]


@pytest.mark.parametrize(
    "plist", sorted((INFRA / "hosts" / "macos").glob("*.plist")), ids=lambda p: p.name
)
def test_launchd_agents_parse_and_point_at_real_scripts(plist: Path) -> None:
    data = plistlib.loads(plist.read_bytes())
    assert data["Label"] == plist.stem
    script = data["ProgramArguments"][1].replace("@REPO@", str(ROOT))
    assert Path(script).is_file(), script
    assert data["EnvironmentVariables"]["HOST"] == "@HOST@"


@pytest.mark.parametrize(
    "unit", sorted((INFRA / "hosts" / "linux").glob("dollarguru-*.*")), ids=lambda p: p.name
)
def test_systemd_units_point_at_real_scripts(unit: Path) -> None:
    text = unit.read_text(encoding="utf-8")
    for match in re.finditer(r"^Exec\w+=(\S+)", text, re.MULTILINE):
        assert Path(match.group(1).replace("@REPO@", str(ROOT))).is_file()
    if unit.suffix == ".timer":
        assert "Persistent=true" in text
    if unit.suffix == ".service":
        assert "LoadCredentialEncrypted=vault-identity:" in text


def test_has_identity_returns_false_instead_of_exiting(tmp_path: Path) -> None:
    """On a fresh Mac read_identity dies (exit 1); has_identity must contain that in a subshell,
    or `secrets.sh init` exits silently before creating the vault (first deploy, 2026-12-14)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool, body in {"uname": "echo Darwin", "security": "exit 44"}.items():
        script = bin_dir / tool
        script.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        script.chmod(0o755)
    probe = f'source "{INFRA}/scripts/lib.sh"; if has_identity; then echo yes; else echo no; fi'
    result = subprocess.run(  # noqa: S603 - fixed argv, test-only
        ["/bin/bash", "-c", probe],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode, result.stdout) == (0, "no\n")


def _run_in_copy(repo: Path, probe: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed argv, test-only
        ["/bin/bash", "-c", f'source "{repo}/infra/scripts/lib.sh"; {probe}'],
        env={"PATH": "/usr/bin:/bin", "HOME": str(repo), **env},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def repo_copy(tmp_path: Path) -> Path:
    """A throwaway git checkout holding lib.sh, so DG_REPO points at it."""
    scripts = tmp_path / "infra" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "lib.sh").write_text((INFRA / "scripts/lib.sh").read_text(encoding="utf-8"))
    (tmp_path / ".gitignore").write_text("*.local.env\n", encoding="utf-8")
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "init"]):
        subprocess.run([*git, *args], check=True, capture_output=True)  # noqa: S603
    return tmp_path


def test_local_build_needs_a_clean_checkout(repo_copy: Path) -> None:
    probe = "require_clean_checkout && echo ok"
    assert _run_in_copy(repo_copy, probe).stdout == "ok\n"
    (repo_copy / "infra" / "mac.local.env").write_text("DG_TAILNET_DNS=x\n", encoding="utf-8")
    assert _run_in_copy(repo_copy, probe).stdout == "ok\n"  # ignored files do not count
    (repo_copy / "stray.py").write_text("print()\n", encoding="utf-8")
    refused = _run_in_copy(repo_copy, probe)
    assert refused.returncode == 1
    assert "uncommitted changes" in refused.stderr
    assert _run_in_copy(repo_copy, probe, DG_ENV_TEST="1").stdout == "ok\n"


def test_unknown_image_source_is_refused(repo_copy: Path) -> None:
    result = _run_in_copy(repo_copy, "resolve_images", DG_IMAGE_SOURCE="dockerhub")
    assert result.returncode == 1
    assert "must be local or registry" in result.stderr


@pytest.mark.parametrize(
    ("has_key", "logged_in", "ok"),
    [(True, False, True), (False, True, True), (False, False, False)],
)
def test_tailnet_needs_an_auth_key_or_a_past_login(
    tmp_path: Path, has_key: bool, logged_in: bool, ok: bool
) -> None:
    """Without either, the sidecar restart-loops (first deploy, 2026-12-14): refuse instead."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f'  *"exec -T vault test -s"*) exit {0 if has_key else 1} ;;\n'
        '  *"volume inspect"*) exit 0 ;;\n'
        f'  *"run --rm"*) exit {0 if logged_in else 1} ;;\n'
        "esac\nexit 3\n",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    result = subprocess.run(  # noqa: S603 - fixed argv, test-only
        ["/bin/bash", "-c", f'source "{INFRA}/scripts/lib.sh"; check_tailnet_login && echo ok'],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "DG_IMAGE": "img"},
        capture_output=True,
        text=True,
        check=False,
    )
    if ok:
        assert result.stdout == "ok\n"
    else:
        assert result.returncode == 1
        assert "make secrets-set NAME=ts_authkey" in result.stderr


def test_only_the_worker_holds_provider_secrets() -> None:
    """M1.3 Q3: Plaid's secret (and Claude's key) never reach the API or any other service."""
    provider = {"plaid_client_id", "plaid_secret", "anthropic_api_key"}
    for name, entry in MANIFEST.items():
        names = set(entry.get("secrets", []) + entry.get("optional", []))
        if name == "worker":
            assert provider <= names
        else:
            assert not provider & names, name
