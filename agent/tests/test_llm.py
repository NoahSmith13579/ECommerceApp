"""The LLM layer: the Anthropic provider's wire format, the record/replay cache and pricing."""

import json
from pathlib import Path

import anthropic
import httpx2
import pytest

from support_agent.llm import (
    AssistantMessage,
    CacheMissError,
    CacheMode,
    CachingProvider,
    LLMError,
    LLMRequest,
    ToolCall,
    ToolResult,
    ToolResultsMessage,
    ToolSpec,
    Usage,
    UserMessage,
)
from support_agent.llm.anthropic_provider import AnthropicProvider
from support_agent.llm.cache import cache_key
from support_agent.llm.pricing import cost_usd
from support_agent.llm.scripted import ScriptedProvider, reply

pytestmark = pytest.mark.anyio

TOOL = ToolSpec(
    name="get_order",
    description="One order.",
    parameters={
        "type": "object",
        "properties": {"order_id": {"type": "integer"}},
        "required": ["order_id"],
    },
)

API_RESPONSE = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "model": "claude-haiku-5-5",
    "content": [
        {"type": "thinking", "thinking": "", "signature": "sig-abc"},
        {"type": "text", "text": "Let me look that up."},
        {
            "type": "tool_use",
            "id": "toolu_1",
            "name": "get_order",
            "input": {"order_id": 12},
        },
    ],
    "stop_reason": "tool_use",
    "stop_sequence": None,
    "usage": {
        "input_tokens": 120,
        "output_tokens": 30,
        "cache_read_input_tokens": 80,
        "cache_creation_input_tokens": 0,
    },
}


def provider_answering(
    response: dict, sent: list[dict], status: int = 200
) -> AnthropicProvider:
    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        return httpx2.Response(status, json=response)

    client = anthropic.AsyncAnthropic(
        api_key="test-key",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    return AnthropicProvider(client)


async def test_anthropic_request_carries_tools_effort_schema_and_tool_results():
    sent: list[dict] = []
    provider = provider_answering(API_RESPONSE, sent)
    request = LLMRequest(
        model="claude-haiku-5-5",
        system="You help customers.",
        messages=[
            UserMessage(text="Where is order 12?"),
            AssistantMessage(
                tool_calls=[
                    ToolCall(id="toolu_0", name="get_order", arguments={"order_id": 12})
                ]
            ),
            ToolResultsMessage(
                results=[
                    ToolResult(
                        call_id="toolu_0",
                        content='{"error":"OrderNotFound"}',
                        is_error=True,
                    )
                ]
            ),
            UserMessage(text="It's order 13 actually."),
        ],
        tools=[TOOL],
        response_schema={"type": "object"},
        effort="low",
        max_tokens=1000,
    )
    await provider.complete(request)

    body = sent[0]
    assert body["model"] == "claude-haiku-5-5"
    assert body["system"] == "You help customers."
    assert body["tools"] == [
        {
            "name": "get_order",
            "description": "One order.",
            "input_schema": TOOL.parameters,
        }
    ]
    assert body["output_config"] == {
        "effort": "low",
        "format": {"type": "json_schema", "schema": {"type": "object"}},
    }
    assert body["cache_control"] == {"type": "ephemeral"}
    assert "temperature" not in body
    roles = [m["role"] for m in body["messages"]]
    assert roles == [
        "user",
        "assistant",
        "user",
    ]  # tool results and the next user text merge into one turn
    last = body["messages"][2]["content"]
    assert last[0] == {
        "type": "tool_result",
        "tool_use_id": "toolu_0",
        "content": '{"error":"OrderNotFound"}',
        "is_error": True,
    }
    assert last[1] == {"type": "text", "text": "It's order 13 actually."}


async def test_anthropic_caches_the_fixed_prompt_apart_from_the_turn_context():
    # Text that differs every turn must come after the breakpoint, or no later turn hits the cache.
    sent: list[dict] = []
    provider = provider_answering(API_RESPONSE, sent)
    await provider.complete(
        LLMRequest(
            model="m",
            system="Fixed.",
            turn_context="This turn.",
            messages=[UserMessage(text="hi")],
        )
    )
    assert sent[0]["system"] == [
        {"type": "text", "text": "Fixed.", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "This turn."},
    ]


async def test_anthropic_response_is_parsed_and_its_blocks_are_replayed_verbatim():
    sent: list[dict] = []
    provider = provider_answering(API_RESPONSE, sent)
    response = await provider.complete(
        LLMRequest(
            model="claude-haiku-5-5", system="s", messages=[UserMessage(text="hi")]
        )
    )

    assert response.text == "Let me look that up."
    assert response.tool_calls == [
        ToolCall(id="toolu_1", name="get_order", arguments={"order_id": 12})
    ]
    assert response.stop_reason == "tool_use"
    assert response.usage == Usage(
        input_tokens=120, output_tokens=30, cache_read_tokens=80, cache_write_tokens=0
    )

    # Within a turn the assistant message goes back exactly as received, thinking signature included.
    follow_up = LLMRequest(
        model="claude-haiku-5-5",
        system="s",
        messages=[UserMessage(text="hi"), response.as_message()],
    )
    await provider.complete(follow_up)
    assert sent[1]["messages"][1]["content"][0] == {
        "type": "thinking",
        "thinking": "",
        "signature": "sig-abc",
    }


async def test_anthropic_errors_become_llm_errors():
    provider = provider_answering(
        {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}},
        [],
        status=529,
    )
    with pytest.raises(LLMError, match="529"):
        await provider.complete(
            LLMRequest(model="m", system="s", messages=[UserMessage(text="hi")])
        )


def request(text: str = "hi", purpose: str = "") -> LLMRequest:
    return LLMRequest(
        model="m", system="s", messages=[UserMessage(text=text)], purpose=purpose
    )


async def test_record_mode_stores_responses_and_serves_repeats_from_disk(
    tmp_path: Path,
):
    inner = ScriptedProvider(reply("Hello!"))
    cache = CachingProvider(inner, tmp_path, CacheMode.RECORD)

    first = await cache.complete(request(purpose="route"))
    second = await cache.complete(
        request(purpose="something else")
    )  # purpose is not part of the key

    assert (first.text, first.cached) == ("Hello!", False)
    assert (second.text, second.cached) == ("Hello!", True)
    assert len(inner.requests) == 1
    [entry] = list(tmp_path.rglob("*.json"))
    assert json.loads(entry.read_text())["purpose"] == "route"


async def test_a_different_request_misses(tmp_path: Path):
    inner = ScriptedProvider(reply("one"), reply("two"))
    cache = CachingProvider(inner, tmp_path, CacheMode.RECORD)
    await cache.complete(request("hi"))
    second = await cache.complete(request("hello"))
    assert second.text == "two"


def test_turn_context_is_part_of_the_key():
    plain, noted = request("hi"), request("hi")
    noted.turn_context = "It is Monday."
    assert cache_key("p", plain) != cache_key("p", noted)


async def test_replay_mode_never_calls_the_provider(tmp_path: Path):
    await CachingProvider(
        ScriptedProvider(reply("recorded")), tmp_path, CacheMode.RECORD
    ).complete(request())
    replay = CachingProvider(ScriptedProvider(), tmp_path, CacheMode.REPLAY)

    assert (await replay.complete(request())).text == "recorded"
    with pytest.raises(CacheMissError):
        await replay.complete(request("never recorded"))


async def test_truncated_answers_are_not_recorded(tmp_path: Path):
    truncated = reply("cut off").model_copy(update={"stop_reason": "max_tokens"})
    await CachingProvider(
        ScriptedProvider(truncated), tmp_path, CacheMode.RECORD
    ).complete(request())
    assert list(tmp_path.rglob("*.json")) == []


def test_cost_is_computed_from_usage_and_unknown_models_have_none():
    usage = Usage(
        input_tokens=1_000_000, output_tokens=100_000, cache_read_tokens=1_000_000
    )
    assert cost_usd("claude-haiku-5-5", usage) == pytest.approx(0.10 + 0.05 + 0.01)
    assert cost_usd("unknown-model", usage) is None
