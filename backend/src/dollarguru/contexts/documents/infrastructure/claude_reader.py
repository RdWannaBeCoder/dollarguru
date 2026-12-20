"""Claude reads one unknown statement PDF (docs/specs/M1.2.md §3.8). Worker only.

One Messages API request per document: the PDF as a base64 document block, a fixed system
prompt, structured outputs bound to `SCHEMA`, adaptive thinking at the configured effort and
server-side refusal fallbacks. No tools of any kind are offered, and the request carries no other
household data. Logs say how the call ended and its token counts, never content.
"""

from __future__ import annotations

import base64
import json
import logging
from typing import Any

import anthropic

from dollarguru.contexts.documents.application.extraction import (
    SCHEMA,
    SYSTEM_PROMPT,
    USER_PROMPT,
    LlmSettings,
)
from dollarguru.contexts.documents.application.ports import ReaderAnswer
from dollarguru.core.secrets import SecretValue

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
TIMEOUT_SECONDS = 600.0


class ClaudeStatementReader:
    def __init__(
        self,
        api_key: SecretValue,
        settings: LlmSettings,
        *,
        client: anthropic.AsyncAnthropic | None = None,
    ) -> None:
        self._settings = settings
        self._client = client or anthropic.AsyncAnthropic(
            api_key=api_key.reveal(), max_retries=2, timeout=TIMEOUT_SECONDS
        )

    def __repr__(self) -> str:
        return f"ClaudeStatementReader(model={self._settings.model!r})"

    async def read(self, pdf: bytes) -> ReaderAnswer:
        s = self._settings
        # Streaming keeps a long answer from hitting the request timeout; the SDK assembles it.
        async with self._client.beta.messages.stream(
            model=s.model,
            max_tokens=s.max_tokens,
            system=SYSTEM_PROMPT,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "document",
                            "source": {
                                "type": "base64",
                                "media_type": "application/pdf",
                                "data": base64.b64encode(pdf).decode("ascii"),
                            },
                        },
                        {"type": "text", "text": USER_PROMPT},
                    ],
                }
            ],
            thinking={"type": "adaptive"},
            output_config={
                "effort": s.effort,  # type: ignore[typeddict-item]
                "format": {"type": "json_schema", "schema": SCHEMA},
            },
            betas=[FALLBACK_BETA],
            fallbacks="default",
        ) as stream:
            message = await stream.get_final_message()
        stop = str(message.stop_reason or "")
        usage = message.usage
        data = _json_answer(message.content) if stop == "end_turn" else None
        log.info(
            "statement read by %s: stop=%s in=%d out=%d",
            message.model,
            stop,
            usage.input_tokens,
            usage.output_tokens,
        )
        return ReaderAnswer(
            model=str(message.model),
            input_tokens=int(usage.input_tokens),
            output_tokens=int(usage.output_tokens),
            data=data,
            stop_reason=stop,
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
