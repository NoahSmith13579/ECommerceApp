"""The interface every LLM provider implements."""

from typing import Protocol

from .messages import LLMRequest, LLMResponse


class LLMError(Exception):
    """The provider failed (after its own retries) or answered with something unusable."""


class LLMProvider(Protocol):
    """One method: complete a request. Implementations retry transient failures themselves."""

    @property
    def name(self) -> str: ...

    async def complete(self, request: LLMRequest) -> LLMResponse: ...
