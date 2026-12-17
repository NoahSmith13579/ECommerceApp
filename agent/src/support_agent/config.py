"""Settings, read from environment variables prefixed SUPPORT_AGENT_ (or a .env file)."""

from pydantic import BaseModel, HttpUrl
from pydantic_settings import BaseSettings, SettingsConfigDict


class RetryPolicy(BaseModel):
    """How the shop client retries 429, 5xx and network errors.

    Delay before retry n (1-based) is uniform(0, min(max_delay, base_delay * 2**(n-1))) ("full jitter"),
    raised to the server's Retry-After when it sends one, but never above max_delay.
    """

    max_attempts: int = 4
    base_delay: float = 0.5
    max_delay: float = 10.0


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SUPPORT_AGENT_", env_file=".env", env_nested_delimiter="__"
    )

    # Base URL of the .NET app, e.g. https://localhost:7001. The agent API lives under /api/agent.
    shop_base_url: HttpUrl = HttpUrl("http://localhost:5000")
    # Seconds per HTTP attempt.
    shop_timeout: float = 10.0
    retry: RetryPolicy = RetryPolicy()
