"""Recorded LLM responses for one scenario, committed to the repo and replayed without a model.

Like CachingProvider a hit needs an identical request, but the recording is one file per scenario, so a
re-recorded conversation replaces the old one, a review shows which scenarios changed, and nothing stale
is left behind. Requests are kept only as hashes of their parts: enough to say what differs on a miss.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from ..llm import CacheMissError, LLMProvider, LLMRequest, LLMResponse
from ..llm.cache import cache_key, request_payload


class RecordingMissError(CacheMissError):
    """A replayed conversation asked for something that was never recorded."""

    def __init__(self, key: str, purpose: str, why: str):
        super().__init__(key, purpose)
        self.args = (f"No recorded response for {purpose} (key {key[:12]}): {why}",)


class Entry(BaseModel):
    key: str
    purpose: str
    # Short hashes of the request's parts, for explaining a miss.
    parts: dict[str, str]
    messages: list[str]
    response: LLMResponse


class Recording(BaseModel):
    scenario: str
    provider: str
    entries: list[Entry] = []

    @classmethod
    def load(cls, path: Path) -> Recording | None:
        if not path.exists():
            return None
        return cls.model_validate_json(path.read_text(encoding="utf-8"))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = self.model_dump(mode="json", exclude_defaults=True)
        text = json.dumps(data, indent=1, ensure_ascii=False)
        path.write_text(text + "\n", encoding="utf-8", newline="\n")


def _short(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _entry(key: str, request: LLMRequest, response: LLMResponse) -> Entry:
    data = request_payload(request)
    del data["messages"]
    return Entry(
        key=key,
        purpose=request.purpose,
        parts={name: _short(value) for name, value in data.items()},
        messages=[
            f"{m.role}:{_short(m.model_dump(mode='json'))}" for m in request.messages
        ],
        response=response,
    )


class RecordingProvider:
    """Serves one scenario's recording. With an inner provider it calls that for what is missing; without
    one it only replays, and a miss raises RecordingMissError."""

    def __init__(self, recording: Recording, inner: LLMProvider | None = None):
        self._recording = recording
        self._by_key = {e.key: e for e in recording.entries}
        self._inner = inner
        # What this conversation used, in order: a new recording keeps only these.
        self.used: dict[str, Entry] = {}

    @property
    def name(self) -> str:
        return self._recording.provider

    async def complete(self, request: LLMRequest) -> LLMResponse:
        key = cache_key(self.name, request)
        entry = self._by_key.get(key)
        if entry is not None:
            self.used[key] = entry
            return entry.response.model_copy(update={"cached": True})
        if self._inner is None:
            raise RecordingMissError(key, request.purpose, self._explain(request))
        response = await self._inner.complete(request)
        entry = _entry(key, request, response)
        self._by_key[key] = self.used[key] = entry
        return response

    def result(self) -> Recording:
        return Recording(
            scenario=self._recording.scenario,
            provider=self.name,
            entries=list(self.used.values()),
        )

    def _explain(self, request: LLMRequest) -> str:
        """Compares the request with the recorded one that should have come next."""
        remaining = [e for e in self._recording.entries if e.key not in self.used]
        if not remaining:
            return "the recording has no more responses"
        expected = remaining[0]
        if expected.purpose != request.purpose:
            return f"the recording continues with {expected.purpose}"
        now = _entry("", request, LLMResponse())
        changed = [n for n, h in now.parts.items() if expected.parts.get(n) != h]
        for i, (a, b) in enumerate(zip(expected.messages, now.messages, strict=False)):
            if a != b:
                changed.append(f"message {i + 1} ({b.partition(':')[0]})")
                break
        else:
            if len(expected.messages) != len(now.messages):
                changed.append("number of messages")
        return "changed since it was recorded: " + (", ".join(changed) or "nothing?")
