"""Settings, read from environment variables prefixed SUPPORT_AGENT_ (or a .env file)."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, HttpUrl, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from .llm import CacheMode, Effort


class RetryPolicy(BaseModel):
    """How the shop client retries 429, 5xx and network errors.

    Delay before retry n (1-based) is uniform(0, min(max_delay, base_delay * 2**(n-1))) ("full jitter"),
    raised to the server's Retry-After when it sends one, but never above max_delay.
    """

    max_attempts: int = 4
    base_delay: float = 0.5
    max_delay: float = 10.0


class AgentConfig(BaseModel):
    """How the agent works. Also what the eval harness varies between runs (Phase 6)."""

    # multi: triage router -> specialist. single: one generalist with every tool, no router.
    orchestration: Literal["multi", "single"] = "multi"
    # The policy guard on proposed actions. Off is for measuring what it adds; the shop's own rules and
    # customer confirmation still apply.
    guard_enabled: bool = True
    # Cheap by default (minimal budget); any model the provider serves works.
    router_model: str = "claude-haiku-5-5"
    specialist_model: str = "claude-haiku-5-5"
    router_effort: Effort | None = "low"
    specialist_effort: Effort | None = "medium"
    specialist_max_tokens: int = 4096
    # Model calls a specialist may make in one turn before the conversation is handed to a person.
    max_steps_per_turn: int = 8
    # Blocked proposals in one turn before the conversation is handed to a person.
    max_guard_blocks_per_turn: int = 3
    # Earlier messages (customer and agent) the specialist sees.
    history_messages: int = 20


class Settings(AgentConfig, BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SUPPORT_AGENT_", env_file=".env", env_nested_delimiter="__"
    )

    # Base URL of the .NET app, e.g. https://localhost:7001. The agent API lives under /api/agent.
    shop_base_url: HttpUrl = HttpUrl("http://localhost:5000")
    # Seconds per HTTP attempt.
    shop_timeout: float = 10.0
    retry: RetryPolicy = RetryPolicy()

    llm_provider: Literal["anthropic"] = "anthropic"
    # Optional: without it the SDK uses ANTHROPIC_API_KEY or an `ant auth login` profile.
    anthropic_api_key: SecretStr | None = None
    llm_timeout: float = 60.0
    # Record/replay cache of LLM responses (off, record, replay); see llm/cache.py.
    llm_cache_mode: CacheMode = CacheMode.OFF
    llm_cache_dir: Path = Path(".llm-cache")

    # Per-turn traces as JSON lines; empty to keep none.
    trace_dir: Path | None = Path("traces")
    # Include the trace in chat responses (development and evals; never for real customers).
    expose_traces: bool = False

    conversation_ttl_minutes: int = 120
    max_conversations: int = 1000
