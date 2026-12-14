from __future__ import annotations

from pathlib import Path

import pytest

from dollarguru.core.secrets import SecretError
from dollarguru.db.settings import DatabaseSettings
from dollarguru.secretstore import DevSecretStore, FileSecretStore, from_env


def _write(folder: Path, **values: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for k, v in values.items():
        (folder / k).write_text(v + "\n", encoding="utf-8")
    return folder


class TestFileStore:
    def test_reads_and_strips_the_newline(self, tmp_path: Path) -> None:
        store = FileSecretStore(_write(tmp_path, dg_app_password="pw-1"))
        assert store.has("dg_app_password")
        assert store.get("dg_app_password").reveal() == "pw-1"

    def test_missing_and_empty(self, tmp_path: Path) -> None:
        store = FileSecretStore(_write(tmp_path, empty=""))
        assert not store.has("nope")
        with pytest.raises(SecretError, match="not available"):
            store.get("nope")
        with pytest.raises(SecretError, match="empty"):
            store.get("empty")

    def test_names_cannot_escape_the_folder(self, tmp_path: Path) -> None:
        with pytest.raises(SecretError):
            FileSecretStore(tmp_path).get("../passwd")

    def test_size_cap(self, tmp_path: Path) -> None:
        (tmp_path / "big").write_bytes(b"x" * (64 * 1024 + 1))
        with pytest.raises(SecretError, match="larger"):
            FileSecretStore(tmp_path).get("big")

    def test_rereads_after_rotation(self, tmp_path: Path) -> None:
        store = FileSecretStore(_write(tmp_path, k="one"))
        (tmp_path / "k").write_text("two", encoding="utf-8")
        assert store.get("k").reveal() == "two"


class TestSelection:
    def test_unset_means_no_store(self) -> None:
        assert from_env({}) is None

    def test_files(self, tmp_path: Path) -> None:
        _write(tmp_path, a="1")
        store = from_env({"DG_SECRET_STORE": "files", "DG_SECRET_DIR": str(tmp_path)})
        assert store is not None
        assert store.get("a").reveal() == "1"

    def test_dev_only_in_dev(self, tmp_path: Path) -> None:
        _write(tmp_path, a="1")
        env = {"DG_SECRET_STORE": "dev", "DG_SECRET_DIR": str(tmp_path)}
        with pytest.raises(SecretError, match="DG_ENV=dev"):
            from_env(env)
        store = from_env({**env, "DG_ENV": "dev"})
        assert isinstance(store, DevSecretStore)
        assert store.has("a")
        assert store.get("a").reveal() == "1"

    def test_unknown_kind(self) -> None:
        with pytest.raises(SecretError, match="unknown"):
            from_env({"DG_SECRET_STORE": "keychain"})


class TestDatabaseSettingsFromSecrets:
    def test_builds_urls_for_the_roles_it_was_given(self, tmp_path: Path) -> None:
        _write(tmp_path, dg_app_password="a/p@ss", dg_auth_password="auth")
        env = {
            "DG_SECRET_STORE": "files",
            "DG_SECRET_DIR": str(tmp_path),
            "DG_DB_HOST": "db",
            "DG_DB_NAME": "dg",
        }
        s = DatabaseSettings.load(env)
        assert s.app_url == "postgresql://dg_app:a%2Fp%40ss@db:5432/dg"
        assert s.auth_url == "postgresql://dg_auth:auth@db:5432/dg"
        assert s.owner_url is None
        assert s.fx_url is None
        assert s.backup_url is None

    def test_refuses_url_variables_in_prod(self, tmp_path: Path) -> None:
        _write(tmp_path, dg_app_password="a")
        env = {
            "DG_SECRET_STORE": "files",
            "DG_SECRET_DIR": str(tmp_path),
            "DG_DATABASE_URL": "postgresql://x@y/z",
        }
        with pytest.raises(RuntimeError, match="must not be set"):
            DatabaseSettings.load(env)

    def test_needs_some_password(self, tmp_path: Path) -> None:
        with pytest.raises(RuntimeError, match="no database password"):
            DatabaseSettings.from_secrets(FileSecretStore(tmp_path), {})

    def test_backup_only_service(self, tmp_path: Path) -> None:
        _write(tmp_path, dg_backup_password="b")
        s = DatabaseSettings.from_secrets(FileSecretStore(tmp_path), {})
        assert s.app_url == s.backup_url == "postgresql://dg_backup:b@postgres:5432/dollarguru"

    def test_console_ops_roles(self, tmp_path: Path) -> None:
        _write(tmp_path, dg_app_password="a", dg_ops_password="o", dg_jobctl_password="j")
        s = DatabaseSettings.from_secrets(FileSecretStore(tmp_path), {})
        assert s.ops_url == "postgresql://dg_ops:o@postgres:5432/dollarguru"
        assert s.jobctl_url == "postgresql://dg_jobctl:j@postgres:5432/dollarguru"

    def test_owner_url(self, tmp_path: Path) -> None:
        _write(tmp_path, dg_owner_password="o")
        env = {"DG_SECRET_STORE": "files", "DG_SECRET_DIR": str(tmp_path)}
        assert DatabaseSettings.owner_url_from_env(env).startswith("postgresql://dg_owner:o@")
        assert DatabaseSettings.owner_url_from_env({"DG_DATABASE_URL_OWNER": "u"}) == "u"
        with pytest.raises(RuntimeError, match="dg_owner"):
            DatabaseSettings.owner_url_from_env({})

    def test_dev_keeps_url_variables(self) -> None:
        s = DatabaseSettings.load({"DG_DATABASE_URL": "postgresql://a@b/c"})
        assert s.app_url == "postgresql://a@b/c"


@pytest.mark.parametrize("value", ["2", "0", "x", "-1"])
def test_api_refuses_several_processes(value: str) -> None:
    from dollarguru.entrypoints.api import refuse_several_processes  # noqa: PLC0415

    with pytest.raises(RuntimeError, match="single API process"):
        refuse_several_processes({"WEB_CONCURRENCY": value})
    refuse_several_processes({})
    refuse_several_processes({"WEB_CONCURRENCY": "1"})
