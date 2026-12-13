from __future__ import annotations

import logging
import pickle

import pytest

from dollarguru.core.secrets import SecretError, SecretValue, check_name


class TestSecretValue:
    def test_reveal_returns_the_text(self) -> None:
        assert SecretValue("hunter2-hunter2").reveal() == "hunter2-hunter2"

    def test_text_never_shows(self, caplog: pytest.LogCaptureFixture) -> None:
        s = SecretValue("hunter2-hunter2")
        assert "hunter2" not in repr(s)
        assert "hunter2" not in str(s)
        assert "hunter2" not in f"{s}"
        assert "hunter2" not in f"{s!r} {s:>40}"
        assert "hunter2" not in repr([s, {"k": s}])
        with caplog.at_level(logging.INFO):
            logging.getLogger("t").info("value %s %r", s, s)
        assert "hunter2" not in caplog.text
        with pytest.raises(ValueError, match=r"^SecretValue\('\*\*\*'\)$"):
            raise ValueError(s)

    def test_cannot_be_pickled(self) -> None:
        with pytest.raises(TypeError):
            pickle.dumps(SecretValue("x"))

    def test_equality_and_hash(self) -> None:
        assert SecretValue("a") == SecretValue("a")
        assert SecretValue("a") != SecretValue("b")
        assert SecretValue("a") != "a"
        assert hash(SecretValue("a")) == hash(SecretValue("a"))

    def test_empty_is_refused(self) -> None:
        with pytest.raises(SecretError):
            SecretValue("")


@pytest.mark.parametrize("name", ["dg_app_password", "kek_v1", "a"])
def test_good_names(name: str) -> None:
    assert check_name(name) == name


@pytest.mark.parametrize("name", ["", "../etc", "Upper", "1abc", "a-b", "a" * 65, "a/b"])
def test_bad_names(name: str) -> None:
    with pytest.raises(SecretError):
        check_name(name)
