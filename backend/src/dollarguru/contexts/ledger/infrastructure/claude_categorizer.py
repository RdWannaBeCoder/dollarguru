"""Claude suggests categories for unknown merchants (docs/specs/M1.8.md §3.5). Worker only.

One Messages API request per batch: a fixed system prompt with our category list, the items as
one JSON text block, structured output bound to that list, no tools. An item is a cleaned
description, "in" or "out" and the kind of account; nothing else about the household is sent.
Logs say how the call ended and its token counts, never content. Claude Haiku 5.5 has no
server-side refusal fallback, so a refusal comes back as no answer.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import anthropic

from dollarguru.contexts.ledger.application.suggestions import Answer, Request, SuggestSettings
from dollarguru.core.secrets import SecretValue

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 120.0


class ClaudeCategorizer:
    def __init__(
        self,
        api_key: SecretValue,
        settings: SuggestSettings,
        *,
        client: anthropic.AsyncAnthropic | None = None,
    ) -> None:
        self.settings = settings
        self._client = client or anthropic.AsyncAnthropic(
            api_key=api_key.reveal(), max_retries=2, timeout=TIMEOUT_SECONDS
        )

    def __repr__(self) -> str:
        return f"ClaudeCategorizer(model={self.settings.model!r})"

    async def ask(self, request: Request) -> Answer:
        s = self.settings
        async with self._client.messages.stream(
            model=s.model,
            max_tokens=s.max_tokens,
            system=request.system,
            messages=[
                {"role": "user", "content": json.dumps({"items": request.items}, sort_keys=True)}
            ],
            thinking={"type": "adaptive"},
            output_config={
                "effort": s.effort,  # type: ignore[typeddict-item]
                "format": {"type": "json_schema", "schema": dict(request.schema)},
            },
        ) as stream:
            message = await stream.get_final_message()
        stop = str(message.stop_reason or "")
        log.info(
            "categories suggested by %s: stop=%s items=%d in=%d out=%d",
            message.model,
            stop,
            len(request.items),
            message.usage.input_tokens,
            message.usage.output_tokens,
        )
        return Answer(
            model=str(message.model),
            input_tokens=int(message.usage.input_tokens),
            output_tokens=int(message.usage.output_tokens),
            data=_json_answer(message.content) if stop == "end_turn" else None,
        )


def _json_answer(content: Any) -> dict[str, Any] | None:
    for block in content:
        if getattr(block, "type", None) == "text":
            try:
                value = json.loads(block.text)
            except ValueError:
                return None
            return value if isinstance(value, dict) else None
    return None
