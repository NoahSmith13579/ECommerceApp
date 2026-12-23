"""LLMProvider for Claude, through the official anthropic SDK (Messages API)."""

from __future__ import annotations

from typing import Any

import anthropic

from .messages import (
    AssistantMessage,
    LLMRequest,
    LLMResponse,
    Message,
    StopReason,
    ToolCall,
    ToolResultsMessage,
    Usage,
    UserMessage,
)
from .provider import LLMError

_STOP_REASONS: dict[str, StopReason] = {
    "end_turn": "end_turn",
    "stop_sequence": "end_turn",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "refusal": "refusal",
}


class AnthropicProvider:
    """Calls Claude. The SDK retries 429/5xx/connection errors itself (max_retries).

    The client is created on first use, so the app can start (and tests can import it) without credentials.
    Credentials come from the environment as usual for the SDK (ANTHROPIC_API_KEY or an `ant auth login`
    profile) unless api_key is given.
    """

    name = "anthropic"

    def __init__(
        self,
        client: anthropic.AsyncAnthropic | None = None,
        *,
        api_key: str | None = None,
        max_retries: int = 2,
        timeout: float = 60.0,
    ):
        self._client = client
        self._api_key = api_key
        self._max_retries = max_retries
        self._timeout = timeout

    def _get_client(self) -> anthropic.AsyncAnthropic:
        if self._client is None:
            self._client = anthropic.AsyncAnthropic(
                api_key=self._api_key,
                max_retries=self._max_retries,
                timeout=self._timeout,
            )
        return self._client

    async def complete(self, request: LLMRequest) -> LLMResponse:
        kwargs = build_request(request)
        try:
            message = await self._get_client().messages.create(**kwargs)
        except anthropic.APIStatusError as exc:
            raise LLMError(
                f"Anthropic API error {exc.status_code}: {exc.message}"
            ) from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError(f"Anthropic API unreachable: {exc}") from exc
        return parse_response(message.to_dict(mode="json"))


def build_request(request: LLMRequest) -> dict[str, Any]:
    """The keyword arguments for messages.create."""
    kwargs: dict[str, Any] = {
        "model": request.model,
        "max_tokens": request.max_tokens,
        "system": _system(request),
        "messages": _messages(request.messages),
        # Caches everything up to the last message, for the next call of the same turn. _system() adds a
        # breakpoint of its own for what later turns and other conversations share.
        "cache_control": {"type": "ephemeral"},
    }
    if request.tools:
        kwargs["tools"] = [
            {"name": t.name, "description": t.description, "input_schema": t.parameters}
            for t in request.tools
        ]
    output_config: dict[str, Any] = {}
    if request.effort:
        output_config["effort"] = request.effort
    if request.response_schema is not None:
        output_config["format"] = {
            "type": "json_schema",
            "schema": request.response_schema,
        }
    if output_config:
        kwargs["output_config"] = output_config
    return kwargs


def _system(request: LLMRequest) -> str | list[dict[str, Any]]:
    """With a turn_context, the fixed part is a block with its own cache breakpoint: tools and
    instructions are then read from the cache although the text after them differs every turn."""
    if not request.turn_context:
        return request.system
    return [
        {
            "type": "text",
            "text": request.system,
            "cache_control": {"type": "ephemeral"},
        },
        {"type": "text", "text": request.turn_context},
    ]


def _messages(messages: list[Message]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for message in messages:
        role, blocks = _to_blocks(message)
        # The API wants user and assistant turns to alternate: merge neighbours with the same role.
        if result and result[-1]["role"] == role:
            result[-1]["content"].extend(blocks)
        else:
            result.append({"role": role, "content": blocks})
    return result


def _to_blocks(message: Message) -> tuple[str, list[dict[str, Any]]]:
    match message:
        case UserMessage(text=text):
            return "user", [{"type": "text", "text": text}]
        case AssistantMessage():
            if message.raw is not None and message.provider == AnthropicProvider.name:
                # Exactly what the API returned, thinking blocks included.
                return "assistant", [dict(block) for block in message.raw]
            blocks: list[dict[str, Any]] = []
            if message.text:
                blocks.append({"type": "text", "text": message.text})
            blocks.extend(
                {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments}
                for c in message.tool_calls
            )
            return "assistant", blocks
        case ToolResultsMessage(results=results):
            return "user", [
                {
                    "type": "tool_result",
                    "tool_use_id": r.call_id,
                    "content": r.content,
                    "is_error": r.is_error,
                }
                for r in results
            ]


def parse_response(message: dict[str, Any]) -> LLMResponse:
    """A Messages API response (as a dict) in neutral form."""
    content: list[dict[str, Any]] = message.get("content") or []
    texts = [b["text"] for b in content if b.get("type") == "text"]
    calls = [
        ToolCall(id=b["id"], name=b["name"], arguments=b.get("input") or {})
        for b in content
        if b.get("type") == "tool_use"
    ]
    usage = message.get("usage") or {}
    return LLMResponse(
        text="\n".join(texts).strip(),
        tool_calls=calls,
        stop_reason=_STOP_REASONS.get(str(message.get("stop_reason")), "other"),
        usage=Usage(
            input_tokens=usage.get("input_tokens") or 0,
            output_tokens=usage.get("output_tokens") or 0,
            cache_read_tokens=usage.get("cache_read_input_tokens") or 0,
            cache_write_tokens=usage.get("cache_creation_input_tokens") or 0,
        ),
        model=str(message.get("model") or ""),
        provider=AnthropicProvider.name,
        # Dropping null fields keeps the blocks valid as request params when replayed.
        raw=[{k: v for k, v in b.items() if v is not None} for b in content],
    )
