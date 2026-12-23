"""Settings, read from environment variables prefixed SUPPORT_AGENT_ (or a .env file)."""

from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, HttpUrl, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .llm import CacheMode, Effort
from .llm.pricing import PRICES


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

    # single: one generalist with every tool. multi: triage router -> specialist. No measurable difference
    # in quality; single at low effort was the cheapest and fastest in the comparisons (docs/evals.md).
    orchestration: Literal["multi", "single"] = "single"
    # The policy guard on proposed actions. Off is for measuring what it adds; the shop's own rules and
    # customer confirmation still apply.
    guard_enabled: bool = True
    # Cheap by default (minimal budget); any model the provider serves works.
    router_model: str = "claude-haiku-5-5"
    specialist_model: str = "claude-haiku-5-5"
    # The router also runs in single mode, to read a free-text answer to a proposed action.
    router_effort: Effort | None = "low"
    specialist_effort: Effort | None = "low"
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

    # Also log one line per turn (outcome, cost, duration) to the support_agent.turns logger.
    trace_log: bool = True

    conversation_ttl_minutes: int = 120
    max_conversations: int = 1000
    # Turns in one conversation; after that the customer starts a new one (bounds history and cost).
    max_turns_per_conversation: int = 40

    # ---- Serving the chat widget ----

    # Browser origins allowed to call the service (CORS), e.g. ["https://shop.example.com"]. Empty: none.
    allowed_origins: list[str] = []
    # Reverse proxies in front of the service that append the client to X-Forwarded-For (Azure Container
    # Apps ingress: 1). 0 trusts no header and uses the connection's address.
    trusted_proxy_hops: int = 0

    # Rate limits; 0 turns one off.
    ip_requests_per_minute: int = 30
    user_messages_per_minute: int = 8
    user_conversations_per_hour: int = 20

    # Daily model spend caps in USD (UTC days), for the whole service and per user. Empty: no cap.
    daily_budget_usd: float | None = 2.0
    user_daily_budget_usd: float | None = 0.10
    # Where today's spend is saved, so a restart does not reset it. Empty: memory only.
    budget_state_file: Path | None = None

    @field_validator("trace_dir", "budget_state_file", mode="before")
    @classmethod
    def _empty_path_is_none(cls, value: object) -> object:
        # An empty environment variable would otherwise become Path("."): the working directory.
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("daily_budget_usd", "user_daily_budget_usd", mode="before")
    @classmethod
    def _empty_cap_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def _caps_need_prices(self) -> Self:
        """A budget cap counts cost from the price table, so every model it uses must have a price."""
        if self.daily_budget_usd is None and self.user_daily_budget_usd is None:
            return self
        unpriced = {self.router_model, self.specialist_model} - PRICES.keys()
        if unpriced:
            raise ValueError(
                f"No price for {', '.join(sorted(unpriced))}: add it to llm/pricing.py, "
                "or turn off the budget caps (empty SUPPORT_AGENT_DAILY_BUDGET_USD and "
                "SUPPORT_AGENT_USER_DAILY_BUDGET_USD)."
            )
        return self
