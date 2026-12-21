# The support-agent service as a Linux container (Azure Container Apps; see docs/deploy-agent.md).
#   docker build -t support-agent agent
#   docker run -p 8000:8000 -e SUPPORT_AGENT_SHOP_BASE_URL=... -e ANTHROPIC_API_KEY=... support-agent
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    # Logs, not files: the container's disk is thrown away. The deployment can point
    # SUPPORT_AGENT_BUDGET_STATE_FILE at a mounted share so the daily budget survives restarts.
    SUPPORT_AGENT_TRACE_DIR="" \
    SUPPORT_AGENT_TRACE_LOG=true

WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install . && useradd --create-home --uid 10001 agent
USER agent

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"
# One worker: conversations, rate limits and the budget live in this process.
CMD ["uvicorn", "support_agent.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-server-header"]
