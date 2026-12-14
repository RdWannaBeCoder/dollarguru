from __future__ import annotations

import io
import os
import stat
from pathlib import Path

import pytest

from dollarguru.core.secrets import SecretError
from dollarguru.entrypoints import vault as cli
from dollarguru.secretstore.vault import (
    DB_ROLES,
    MARKER,
    Manifest,
    Vault,
    generated_defaults,
    new_identity,
    parse_identity,
    read_vault,
    recipient_of,
    rotation_sql,
    unlock,
    write_vault,
)

MANIFEST = Manifest.parse(
    {
        "services": {
            "api": {"uid": 10001, "secrets": ["dg_app_password"], "optional": ["hb"]},
            "postgres": {"uid": 999, "secrets": ["postgres_password", "dg_app_password"]},
        }
    }
)


class TestVault:
    def test_round_trip(self, tmp_path: Path) -> None:
        ident = parse_identity(new_identity())
        path = tmp_path / "v" / "secrets.age"
        write_vault(path, Vault({"a": "1"}), ident)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert read_vault(path, ident).values == {"a": "1"}
        write_vault(path, Vault({"a": "plain-text-marker"}), ident)
        assert (tmp_path / "v" / "secrets.prev").exists()
        assert b"plain-text-marker" not in path.read_bytes()  # encrypted

    def test_wrong_identity(self, tmp_path: Path) -> None:
        path = tmp_path / "secrets.age"
        write_vault(path, Vault({"a": "1"}), parse_identity(new_identity()))
        with pytest.raises(SecretError, match="does not open"):
            read_vault(path, parse_identity(new_identity()))

    def test_missing_file_and_bad_identity(self, tmp_path: Path) -> None:
        with pytest.raises(SecretError, match="no vault"):
            read_vault(tmp_path / "x", parse_identity(new_identity()))
        with pytest.raises(SecretError, match="not a valid"):
            parse_identity("AGE-SECRET-KEY-1NOPE")

    def test_defaults_cover_every_role(self) -> None:
        d = generated_defaults()
        for role in ("postgres", *DB_ROLES):
            assert len(d[f"{role}_password"]) == 48
        assert {"kek_v1", "restic_password"} <= set(d)
        assert generated_defaults()["kek_v1"] != d["kek_v1"]

    def test_edits(self) -> None:
        v = Vault({"a": "1"}).with_value("b", "2")
        assert v.names() == ["a", "b"]
        assert v.without("a").names() == ["b"]
        with pytest.raises(SecretError):
            v.without("zzz")
        with pytest.raises(SecretError):
            v.with_value("c", "")
        with pytest.raises(SecretError):
            v.with_value("Bad Name", "x")

    def test_rotation_sql(self) -> None:
        assert rotation_sql("dg_app", "ab'c") == "ALTER ROLE dg_app PASSWORD 'ab''c';\n"
        with pytest.raises(SecretError):
            rotation_sql("postgres; DROP", "x")


class TestManifest:
    @pytest.mark.parametrize(
        "doc",
        [
            None,
            {"services": []},
            {"services": {"a": []}},
            {"services": {"a": {"uid": -1}}},
            {"services": {"a": {"uid": True}}},
            {"services": {"a": {"uid": 1, "secrets": ["x"], "optional": ["x"]}}},
            {"services": {"a": {"uid": 1, "secrets": ["../x"]}}},
        ],
    )
    def test_invalid(self, doc: object) -> None:
        with pytest.raises(SecretError):
            Manifest.parse(doc)

    def test_lookup(self) -> None:
        assert MANIFEST.service("api").required == ("dg_app_password",)
        with pytest.raises(SecretError):
            MANIFEST.service("nope")


class TestUnlock:
    def test_each_service_gets_only_its_entries(self, tmp_path: Path) -> None:
        v = Vault({"dg_app_password": "a", "postgres_password": "p", "other": "o"})
        written = unlock(v, MANIFEST, tmp_path, chown=False)
        assert written == {
            "api": ["dg_app_password"],
            "postgres": ["postgres_password", "dg_app_password"],
        }
        assert sorted(os.listdir(tmp_path / "api")) == ["dg_app_password"]
        f = tmp_path / "api" / "dg_app_password"
        assert f.read_text() == "a"
        assert stat.S_IMODE(f.stat().st_mode) == 0o400
        assert stat.S_IMODE((tmp_path / "api").stat().st_mode) == 0o500
        assert (tmp_path / MARKER).exists()

    def test_optional_entries_when_present(self, tmp_path: Path) -> None:
        v = Vault({"dg_app_password": "a", "postgres_password": "p", "hb": "u"})
        unlock(v, MANIFEST, tmp_path, services=["api"], chown=False)
        assert sorted(os.listdir(tmp_path / "api")) == ["dg_app_password", "hb"]
        assert not (tmp_path / "postgres").exists()

    def test_re_unlock_replaces_the_folder(self, tmp_path: Path) -> None:
        unlock(
            Vault({"dg_app_password": "a", "postgres_password": "p", "hb": "u"}),
            MANIFEST,
            tmp_path,
            chown=False,
        )
        unlock(
            Vault({"dg_app_password": "b", "postgres_password": "p"}),
            MANIFEST,
            tmp_path,
            chown=False,
        )
        assert sorted(os.listdir(tmp_path / "api")) == ["dg_app_password"]
        assert (tmp_path / "api" / "dg_app_password").read_text() == "b"
        assert not [p for p in os.listdir(tmp_path / "api") if p.startswith(".")]

    def test_re_unlock_keeps_the_folder_so_mounts_stay_valid(self, tmp_path: Path) -> None:
        v = Vault({"dg_app_password": "a", "postgres_password": "p"})
        unlock(v, MANIFEST, tmp_path, chown=False)
        inode = (tmp_path / "api").stat().st_ino
        unlock(v.with_value("dg_app_password", "b"), MANIFEST, tmp_path, chown=False)
        assert (tmp_path / "api").stat().st_ino == inode

    def test_missing_required_writes_nothing(self, tmp_path: Path) -> None:
        with pytest.raises(SecretError, match="postgres_password"):
            unlock(Vault({"dg_app_password": "a"}), MANIFEST, tmp_path, chown=False)
        assert os.listdir(tmp_path) == []


def _cli(argv: list[str], stdin: str = "") -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(argv, io.StringIO(stdin), out)
    return code, out.getvalue()


class TestCli:
    def test_lifecycle(self, tmp_path: Path) -> None:
        code, ident = _cli(["keygen"])
        assert code == 0
        assert ident.startswith("AGE-SECRET-KEY-1")
        v = str(tmp_path / "secrets.age")
        code, kit = _cli(["init", "--vault", v], ident)
        assert code == 0
        assert ident.strip() in kit
        assert "restic password" in kit
        # A second init refuses to overwrite.
        assert _cli(["init", "--vault", v], ident)[0] == 2
        code, names = _cli(["list", "--vault", v], ident)
        assert "dg_backup_password" in names.split()
        # Set and unset; the value comes from stdin after the identity.
        assert _cli(["set", "ts_authkey", "--vault", v], ident + "tskey-abc\n")[0] == 0
        assert "ts_authkey" in _cli(["list", "--vault", v], ident)[1]
        assert _cli(["unset", "ts_authkey", "--vault", v], ident)[0] == 0
        assert "ts_authkey" not in _cli(["list", "--vault", v], ident)[1]
        # Fingerprint is the public recipient, never the identity.
        code, fp = _cli(["fingerprint"], ident)
        assert fp.strip() == recipient_of(parse_identity(ident))
        assert ident.strip() not in fp

    def test_check_and_unlock(self, tmp_path: Path) -> None:
        ident = _cli(["keygen"])[1]
        v = str(tmp_path / "secrets.age")
        _cli(["init", "--vault", v], ident)
        m = tmp_path / "m.yaml"
        m.write_text("services:\n  api: {uid: 10001, secrets: [dg_app_password]}\n")
        assert _cli(["check", "--vault", v, "--manifest", str(m)], ident)[0] == 0
        m2 = tmp_path / "m2.yaml"
        m2.write_text("services:\n  api: {uid: 10001, secrets: [ts_authkey]}\n")
        code, out = _cli(["check", "--vault", v, "--manifest", str(m2)], ident)
        assert code == 1
        assert "ts_authkey" in out
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        code, out = _cli(
            ["unlock", "--vault", v, "--manifest", str(m), "--out", str(out_dir)], ident
        )
        assert code == 0
        assert "api: 1 secret(s)" in out

    def test_rekey(self, tmp_path: Path) -> None:
        old = _cli(["keygen"])[1]
        new = _cli(["keygen"])[1]
        v = str(tmp_path / "secrets.age")
        _cli(["init", "--vault", v], old)
        assert _cli(["rekey", "--vault", v], old + new)[0] == 0
        assert _cli(["list", "--vault", v], old)[0] == 2
        assert _cli(["list", "--vault", v], new)[0] == 0

    def test_rotate_writes_sql_and_updates_the_vault(self, tmp_path: Path) -> None:
        ident = _cli(["keygen"])[1]
        v = tmp_path / "secrets.age"
        _cli(["init", "--vault", str(v)], ident)
        before = read_vault(v, parse_identity(ident)).values["dg_app_password"]
        code, sql = _cli(["rotate-db-password", "dg_app", "--vault", str(v)], ident)
        after = read_vault(v, parse_identity(ident)).values["dg_app_password"]
        assert code == 0
        assert after != before
        assert sql == f"ALTER ROLE dg_app PASSWORD '{after}';\n"

    def test_rotate_refuses_a_terminal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ident = _cli(["keygen"])[1]
        v = str(tmp_path / "secrets.age")
        _cli(["init", "--vault", v], ident)
        out = io.StringIO()
        monkeypatch.setattr(out, "isatty", lambda: True)
        assert (
            cli.main(["rotate-db-password", "dg_app", "--vault", v], io.StringIO(ident), out) == 2
        )

    def test_stdin_must_carry_the_identity(self, tmp_path: Path) -> None:
        assert _cli(["list", "--vault", str(tmp_path / "x")], "")[0] == 2
