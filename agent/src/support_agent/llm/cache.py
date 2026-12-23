"""Record/replay cache in front of any LLMProvider.

Keyed by a hash of the provider name and the whole request (model, system prompt, messages, tools, schema,
effort), so a hit is an identical request and returns the identical response at no cost. One JSON file per
entry, readable and diffable, so a recorded set can be committed and replayed in CI.

Modes:
* off     - always call the provider.
* record  - read-through: return a hit, otherwise call the provider and store the response.
* replay  - only hits; a miss raises CacheMissError (the run needs a request nobody recorded).

A hit only happens when everything the model sees is the same, tool results included: to replay a whole
conversation, the shop data it reads must be the same too.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from .messages import LLMRequest, LLMResponse
from .provider import LLMError, LLMProvider


class CacheMode(StrEnum):
    OFF = "off"
    RECORD = "record"
    REPLAY = "replay"


class CacheMissError(LLMError):
    """Replay mode met a request that was never recorded."""

    def __init__(self, key: str, purpose: str):
        super().__init__(
            f"No recorded LLM response for {purpose or 'request'} (key {key})"
        )
        self.key = key
        self.purpose = purpose


def request_payload(request: LLMRequest) -> dict[str, Any]:
    """What the model sees, as JSON. An empty turn_context is left out: it changes nothing."""
    data = request.model_dump(mode="json", exclude={"purpose"})
    if not request.turn_context:
        del data["turn_context"]
    return data


def cache_key(provider: str, request: LLMRequest) -> str:
    payload = {
        "provider": provider,
        "request": request_payload(request),
    }
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


class CachingProvider:
    def __init__(self, inner: LLMProvider, directory: Path, mode: CacheMode):
        self._inner = inner
        self._directory = directory
        self.mode = mode

    @property
    def name(self) -> str:
        return self._inner.name

    async def complete(self, request: LLMRequest) -> LLMResponse:
        if self.mode == CacheMode.OFF:
            return await self._inner.complete(request)

        key = cache_key(self._inner.name, request)
        path = self._directory / key[:2] / f"{key}.json"
        if path.exists():
            entry = json.loads(path.read_text(encoding="utf-8"))
            response = LLMResponse.model_validate(entry["response"])
            return response.model_copy(update={"cached": True})
        if self.mode == CacheMode.REPLAY:
            raise CacheMissError(key, request.purpose)

        response = await self._inner.complete(request)
        if response.stop_reason in ("end_turn", "tool_use"):
            # Truncated and refused answers are not worth replaying.
            self._write(path, key, request, response)
        return response

    def _write(
        self, path: Path, key: str, request: LLMRequest, response: LLMResponse
    ) -> None:
        entry = {
            "key": key,
            "provider": self._inner.name,
            "purpose": request.purpose,
            "recorded_at": datetime.now(UTC).isoformat(),
            "request": request.model_dump(mode="json"),
            "response": response.model_dump(mode="json"),
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write then rename, so a concurrent reader never sees half a file.
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(entry, f, indent=1, ensure_ascii=False)
        os.replace(tmp, path)
