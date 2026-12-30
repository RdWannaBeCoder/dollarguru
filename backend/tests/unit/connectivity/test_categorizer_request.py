"""Exactly what leaves the server for a category suggestion (docs/specs/M1.8.md §3.5, §9)."""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID, uuid4

import anthropic
import httpx2
import pytest

from dollarguru.contexts.documents.application.extraction import cost_micros
from dollarguru.contexts.ledger.application import suggestions
from dollarguru.contexts.ledger.application.classification import CategoryRow
from dollarguru.contexts.ledger.infrastructure.claude_categorizer import ClaudeCategorizer
from dollarguru.core.secrets import SecretValue
from dollarguru.engines.ai_questions import Question

FOOD, DINING, SALARY = UUID(int=1), UUID(int=2), UUID(int=3)
CATEGORIES = [
    CategoryRow(FOOD, "groceries", "essential", "Groceries"),
    CategoryRow(DINING, "dining", "discretionary", "Dining out"),
    CategoryRow(SALARY, "salary", "income", "Salary"),
    CategoryRow(uuid4(), "transfer", "transfer", "Transfer"),
    CategoryRow(uuid4(), "savings_tfsa", "savings", "TFSA"),
    CategoryRow(uuid4(), "uncategorized", "discretionary", "Uncategorized"),
    CategoryRow(uuid4(), None, "discretionary", "Our secret boat"),
    CategoryRow(uuid4(), "old", "discretionary", "Old", archived=True),
]
ITEMS = [
    Question("zzq kiosk", "out", "credit_card"),
    Question("northern widgets", "in", "depository"),
]


def _sse(events: list[dict[str, Any]]) -> bytes:
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events)


def _answer(text: str, stop: str = "end_turn") -> bytes:
    usage = {"input_tokens": 900, "output_tokens": 1}
    message = {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
        "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage,
    }  # fmt: skip
    return _sse(
        [
            {"type": "message_start", "message": message},
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": text},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop, "stop_sequence": None},
                "usage": {"output_tokens": 40},
            },
            {"type": "message_stop"},
        ]
    )


async def _ask(reply: bytes) -> tuple[dict[str, Any], suggestions.Answer]:
    sent: list[dict[str, Any]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=reply)

    client = anthropic.AsyncAnthropic(
        api_key="test", http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handle))
    )
    asker = ClaudeCategorizer(SecretValue("test"), suggestions.SuggestSettings(), client=client)
    offered = suggestions.offered(CATEGORIES)
    answer = await asker.ask(suggestions.build_request(ITEMS, offered))
    [body] = sent
    return body, answer


@pytest.mark.anyio
async def test_the_whole_request(caplog: pytest.LogCaptureFixture) -> None:
    said = json.dumps({"answers": [{"n": 1, "category": "dining"}, {"n": 2, "category": "unsure"}]})
    with caplog.at_level(logging.INFO):
        body, answer = await _ask(_answer(said))
    system = body.pop("system")
    assert system.endswith(
        "Categories:\n- dining: Dining out (discretionary)\n- groceries: Groceries (essential)\n"
        "- salary: Salary (income)"
    )
    assert "boat" not in system
    schema = body.pop("output_config")
    assert schema["effort"] == "low"
    assert schema["format"]["type"] == "json_schema"
    item = schema["format"]["schema"]["properties"]["answers"]["items"]
    assert item["properties"]["category"]["enum"] == ["dining", "groceries", "salary", "unsure"]
    assert body == {
        "model": "claude-haiku-5-5",
        "max_tokens": 16_000,
        "stream": True,
        "thinking": {"type": "adaptive"},
        "messages": [
            {
                "role": "user",
                "content": '{"items": [{"account": "credit card", "description": "zzq kiosk", '
                '"money": "out", "n": 1}, {"account": "depository", '
                '"description": "northern widgets", "money": "in", "n": 2}]}',
            }
        ],
    }
    offered = suggestions.offered(CATEGORIES)
    assert suggestions.read_answer(ITEMS, offered, answer.data) == [
        (ITEMS[0], DINING), (ITEMS[1], None),
    ]  # fmt: skip
    assert (answer.input_tokens, answer.output_tokens) == (900, 40)
    assert "kiosk" not in caplog.text


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("text", "stop"),
    [("", "refusal"), ("{", "end_turn"), ("[1]", "end_turn"), ("{}", "max_tokens")],
)
async def test_a_refusal_or_broken_answer_is_no_answer(text: str, stop: str) -> None:
    _, answer = await _ask(_answer(text, stop))
    assert answer.data is None
    assert suggestions.read_answer(ITEMS, CATEGORIES, None) == [(ITEMS[0], None), (ITEMS[1], None)]


def test_answers_outside_our_list_count_as_unsure() -> None:
    offered = suggestions.offered(CATEGORIES)
    data: dict[str, Any] = {
        "answers": [
            {"n": 1, "category": "transfer"},
            {"n": 2, "category": "dining"},
            {"n": 2, "category": "groceries"},
            {"n": 9, "category": "dining"},
            {"n": True, "category": "dining"},
            "noise",
        ]
    }
    assert suggestions.read_answer(ITEMS, offered, data) == [(ITEMS[0], None), (ITEMS[1], None)]


def test_small_calls_never_cost_nothing() -> None:
    prices = suggestions.SuggestSettings().prices
    assert cost_micros(prices, "claude-haiku-5-5", 1, 0) == 1  # US$0.0000001 rounded up
    assert cost_micros(prices, "claude-haiku-5-5", 1_000_000, 1_000_000) == 600_000


def test_the_taxonomy_version_follows_the_list() -> None:
    offered = suggestions.offered(CATEGORIES)
    assert suggestions.taxonomy_version(offered) != suggestions.taxonomy_version(offered[1:])
