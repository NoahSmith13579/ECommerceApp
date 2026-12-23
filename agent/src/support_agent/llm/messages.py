"""Provider-neutral request/response types for LLM calls.

The orchestration code only speaks these types; each provider translates them to its own API. They are
pydantic models so a request can be hashed and a response stored as JSON (see cache.py).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field


class ToolSpec(BaseModel):
    """A tool the model may call. parameters is a JSON Schema object."""

    name: str
    description: str
    parameters: dict[str, Any]


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any]


class UserMessage(BaseModel):
    role: Literal["user"] = "user"
    text: str


class AssistantMessage(BaseModel):
    role: Literal["assistant"] = "assistant"
    text: str = ""
    tool_calls: list[ToolCall] = []
    # The provider's own content blocks for this message (e.g. thinking blocks with signatures). A provider
    # replays them verbatim when the message goes back to it within a turn; other providers use text/tool_calls.
    provider: str | None = None
    raw: list[dict[str, Any]] | None = None


class ToolResult(BaseModel):
    call_id: str
    content: str
    is_error: bool = False


class ToolResultsMessage(BaseModel):
    """The results of every tool call in the previous assistant message, in one message."""

    role: Literal["tool"] = "tool"
    results: list[ToolResult]


Message = Annotated[
    UserMessage | AssistantMessage | ToolResultsMessage, Field(discriminator="role")
]

Effort = Literal["low", "medium", "high"]


class LLMRequest(BaseModel):
    model: str
    # Fixed instructions: the same text in every call of one kind, so providers can cache them (with tools).
    system: str
    # Instructions for this turn only, read after system. Kept apart so that they don't undo its caching.
    turn_context: str = ""
    messages: list[Message]
    tools: list[ToolSpec] = []
    # When set, the reply is JSON matching this schema (structured output) instead of free text.
    response_schema: dict[str, Any] | None = None
    max_tokens: int = 4096
    effort: Effort | None = None
    # What the call is for ("route", "specialist:orders"): for traces only, not part of the cache key.
    purpose: str = ""


StopReason = Literal["end_turn", "tool_use", "max_tokens", "refusal", "other"]


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
        )


class LLMResponse(BaseModel):
    text: str = ""
    tool_calls: list[ToolCall] = []
    stop_reason: StopReason = "end_turn"
    usage: Usage = Usage()
    model: str = ""
    provider: str = ""
    raw: list[dict[str, Any]] | None = None
    # True when served from the record/replay cache (no tokens were spent).
    cached: bool = False

    def as_message(self) -> AssistantMessage:
        return AssistantMessage(
            text=self.text,
            tool_calls=self.tool_calls,
            provider=self.provider,
            raw=self.raw,
        )
