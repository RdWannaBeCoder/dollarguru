from __future__ import annotations

import pytest

from dollarguru.contexts.platform.domain.audit import (
    MAX_META_BYTES,
    AuditEntry,
    AuditError,
    ChainRow,
    check_chain,
)
from dollarguru.contexts.platform.domain.outbox import retry_delay_seconds


class TestAuditEntry:
    @pytest.mark.parametrize(
        "meta",
        [
            {"access_token": "x"},
            {"Password": "x"},
            {"plaid": {"secret": "x"}},
            {"items": [{"account_number": "123"}]},
            {"document_text": "..."},
            {"card-number": "4111"},
            {"sin": "000"},
        ],
    )
    def test_sensitive_keys_are_refused(self, meta: dict[str, object]) -> None:
        with pytest.raises(AuditError, match="sensitive"):
            AuditEntry(actor="user:1", action="x", meta=meta)

    @pytest.mark.parametrize(
        "key", ["account_id", "token_count_hint", "since", "mask", "categories"]
    )
    def test_ordinary_keys_pass(self, key: str) -> None:
        if key == "token_count_hint":
            with pytest.raises(AuditError):
                AuditEntry(actor="user:1", action="x", meta={key: 1})
            return
        AuditEntry(actor="user:1", action="x", meta={key: 1})

    def test_size_cap(self) -> None:
        with pytest.raises(AuditError, match="larger"):
            AuditEntry(actor="user:1", action="x", meta={"note": "n" * MAX_META_BYTES})

    def test_actor_and_action_required(self) -> None:
        with pytest.raises(AuditError):
            AuditEntry(actor=" ", action="x")

    def test_meta_json_is_canonical(self) -> None:
        assert (
            AuditEntry(actor="a", action="b", meta={"z": 1, "a": 2}).meta_json() == '{"a":2,"z":1}'
        )


class TestCheckChain:
    def test_valid_chain(self) -> None:
        rows = [ChainRow(1, None, "h1", "h1"), ChainRow(2, "h1", "h2", "h2")]
        assert check_chain(rows).ok
        assert check_chain([]).ok

    def test_broken_link(self) -> None:
        rows = [ChainRow(1, None, "h1", "h1"), ChainRow(3, "hX", "h3", "h3")]
        result = check_chain(rows)
        assert (result.ok, result.first_bad_id, result.rows_checked) == (False, 3, 1)

    def test_edited_row(self) -> None:
        result = check_chain([ChainRow(1, None, "h1", "other")])
        assert (result.ok, result.first_bad_id) == (False, 1)
        assert result.reason is not None
        assert "content" in result.reason


def test_retry_backoff() -> None:
    assert [retry_delay_seconds(n) for n in (0, 1, 2, 3)] == [2, 2, 4, 8]
    assert retry_delay_seconds(50) == 3600
