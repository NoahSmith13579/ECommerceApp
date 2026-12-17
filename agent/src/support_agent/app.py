"""The agent service's HTTP entry point. Chat endpoints arrive in Phase 3.

Run locally:  uvicorn support_agent.app:app --reload --port 8000
"""

from fastapi import FastAPI

from . import __doc__ as description
from .config import Settings

settings = Settings()

app = FastAPI(title="ShoppingApp support agent", description=description or "")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
