"""`cli dev-token`: a dev-only way to get tokens for a seeded Rivera user (M0.4 §3.1)."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from dollarguru.entrypoints import cli
from support.db import Households, Urls
from support.identity import BUNDLE_ID, ORIGIN, TEAM_ID
from support.identity_app import World, world


@pytest.fixture
def env(urls: Urls, households: Households, monkeypatch: pytest.MonkeyPatch) -> Urls:
    for name, value in {
        "DG_ENV": "dev",
        "DG_APPLE_TEAM_ID": TEAM_ID,
        "DG_APPLE_BUNDLE_ID": BUNDLE_ID,
        "DG_WEB_ORIGIN": ORIGIN,
        "DG_DATABASE_URL": urls.app,
        "DG_DATABASE_URL_AUTH": urls.auth,
    }.items():
        monkeypatch.setenv(name, value)
    return urls


@pytest.fixture
def w(env: Urls) -> Iterator[World]:
    from dollarguru.contexts.identity.application.context import Environment  # noqa: PLC0415

    with world(env, environment=Environment.DEV) as made:
        made.clock.at = datetime.now(UTC)
        yield made


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> dict[str, str]:
    assert cli.main(["dev-token", *argv]) == 0
    return json.loads(capsys.readouterr().out)


def test_dev_token_signs_in_a_seeded_user(
    w: World, households: Households, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key = tmp_path / "device.pem"
    out = run(capsys, "--user", "alex_user", "--key-out", str(key))
    assert out["access_token"].startswith("dga_")
    assert stat.S_IMODE(os.stat(key).st_mode) == 0o600
    assert b"PRIVATE KEY" in key.read_bytes()
    me = w.client.get("/v1/me", headers={"Authorization": f"Bearer {out['access_token']}"})
    assert me.status_code == 200, me.text
    assert me.json()["current_household_id"] == str(households.a)


def test_dev_token_refuses_outside_dev(env: Urls, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DG_ENV", "prod")
    with pytest.raises(SystemExit, match="DG_ENV=dev"):
        cli.main(["dev-token"])


def test_dev_token_refuses_unknown_and_unseeded_users(
    env: Urls, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(SystemExit, match="unknown seed user"):
        cli.main(["dev-token", "--user", "nobody"])
    seed = tmp_path / "seed.yaml"
    seed.write_text('users:\n  - {key: ghost, apple_sub: "000000.ghost.0009"}\n')
    monkeypatch.setattr(cli.seeded_apple_sub, "__defaults__", (seed,))
    with pytest.raises(SystemExit, match="Rivera"):
        cli.main(["dev-token", "--user", "ghost"])
