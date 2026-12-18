"""A provider that plays back scripted responses: for tests and offline runs, no network or tokens."""

from __future__ import annotations

import itertools
import json
from collections.abc import Callable
from typing import Any

from .messages import LLMRequest, LLMResponse, ToolCall, Usage
from .provider import LLMError

Script = LLMResponse | Callable[[LLMRequest], LLMResponse]

_ids = itertools.count(1)


def reply(text: str) -> LLMResponse:
    return LLMResponse(
        text=text, stop_reason="end_turn", usage=Usage(input_tokens=10, output_tokens=5)
    )


def call(name: str, /, **arguments: Any) -> LLMResponse:
    """A response that calls one tool."""
    return calls((name, arguments))


def calls(*tool_calls: tuple[str, dict[str, Any]]) -> LLMResponse:
    """A response that calls several tools at once."""
    return LLMResponse(
        tool_calls=[
            ToolCall(id=f"call_{next(_ids)}", name=name, arguments=args)
            for name, args in tool_calls
        ],
        stop_reason="tool_use",
        usage=Usage(input_tokens=10, output_tokens=5),
    )


def structured(value: dict[str, Any]) -> LLMResponse:
    """A structured-output response (the JSON text a response_schema request gets back)."""
    return reply(json.dumps(value))


class ScriptedProvider:
    """Answers each request with the next scripted response, and records every request it saw."""

    name = "scripted"

    def __init__(self, *script: Script, model: str = "scripted-model"):
        self.script: list[Script] = list(script)
        self.requests: list[LLMRequest] = []
        self.model = model

    def add(self, *script: Script) -> None:
        self.script.extend(script)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if not self.script:
            raise LLMError(
                f"Script exhausted at request {len(self.requests)} ({request.purpose})"
            )
        step = self.script.pop(0)
        response = step(request) if callable(step) else step
        return response.model_copy(
            update={"model": request.model, "provider": self.name}
        )
