# Deploying the support agent

The shop (.NET) runs on a Windows App Service plan. The agent (Python) needs Linux, so it runs separately
on **Azure Container Apps** (consumption plan). The browser talks to both:

```
browser ──cookie──▶ shop: POST /api/agent/token ─▶ 15-minute agent token
browser ──Bearer──▶ agent (Container App) ──Bearer──▶ shop: /api/agent/*
```

The chat widget appears only when the shop's `SupportChat__AgentUrl` setting is set, so the shop works
the same with or without the agent.

## What it costs, and what stops it costing more

| Item | Cost |
| --- | --- |
| Container App, 0.25 vCPU / 0.5 GiB, scales to zero | Inside the monthly free grant for demo traffic |
| Log Analytics (30-day retention, 1 GB/day cap) | Inside the free 5 GB/month |
| Storage account (file share for the budget ledger) | Well under a cent a month: pay-as-you-go bills the few KB used plus one write per turn, not the 1 GiB quota |
| Images on GitHub Container Registry | Free for public images |
| Model calls | Capped (below) |

Model spend has several limits, each in a different place:

1. **Per-customer daily cap**: `SUPPORT_AGENT_USER_DAILY_BUDGET_USD` (default $0.10). Then 429 `UserBudgetExhausted`.
2. **Service daily cap**: `SUPPORT_AGENT_DAILY_BUDGET_USD` (default $2.00). Then 503 `BudgetExhausted`
   for everyone until midnight UTC. The ledger is saved on the file share, so a restart or scale-to-zero does
   not reset it.
3. **Rate limits**: per client IP (30 requests/min), per user (8 messages/min, 20 new conversations/hour).
   "Try the demo" accounts are free to create, so the per-IP limit matters as much as the per-user one.
4. **Per-turn bound**: `max_steps_per_turn` × `specialist_max_tokens`; conversations end after 40 turns.
5. **The backstop: set a monthly spend limit on the Anthropic API key's workspace in the Anthropic
   console.** The caps above count cost from the price table in `agent/src/support_agent/llm/pricing.py`.
   If that table is wrong, or several turns run at once just under the cap, the console limit still holds.

Caps are checked before a turn and charged after it, so a busy service can overshoot by the turns already in
flight. The service runs as a single replica (`maxReplicas: 1`) because the limits and conversations live in
its memory.

## One-time setup

You need the Azure CLI (`az login`) and an Anthropic API key.

1. **Make the image pullable.** Merge to `master` once: the `agent-image` job pushes
   `ghcr.io/<owner>/ecommerceapp-support-agent`. On GitHub, open the package and set its visibility to
   **Public** (it holds no secrets). Otherwise Container Apps needs registry credentials.

2. **Create the resources:**

   ```bash
   az group create -n shop-agent-rg -l <region>
   az deployment group create -g shop-agent-rg -f infra/agent.bicep \
     -p shopUrl=https://<your-shop>.azurewebsites.net \
        anthropicApiKey=<key>
   ```

   The output `agentUrl` is the agent's address. Optional parameters: `dailyBudgetUsd`, `userDailyBudgetUsd`,
   `allowedOrigins` (add a custom domain here), `image`.

3. **Point the shop at it** (App Service → Configuration, or):

   ```bash
   az webapp config appsettings set -g <shop-rg> -n ECommerceShoppingApp --settings \
     SupportChat__AgentUrl=<agentUrl> \
     AgentApi__SigningKey=$(openssl rand -base64 32)
   ```

   Without a fixed `AgentApi__SigningKey`, tokens die whenever the shop restarts (the widget recovers by
   getting a new one, but a fixed key is better).

4. **Let CI deploy new images.** In the GitHub repository, add the *variables* (not secrets)
   `AGENT_CONTAINER_APP` (the `containerAppName` output, `shopagent-app` by default) and
   `AGENT_RESOURCE_GROUP` (`shop-agent-rg`). The `deploy-agent` job uses the same Azure login as the shop's
   deployment, so give that identity the **Contributor** role on the agent's resource group:

   ```bash
   az role assignment create --assignee <client-id of the AZUREAPPSERVICE_CLIENTID secret> \
     --role Contributor --scope $(az group show -n shop-agent-rg --query id -o tsv)
   ```

   Until the variables are set, `deploy-agent` is skipped and master deploys only the shop, as before.

## Operating it

- **Logs:** each turn writes one line, `support_agent.turns: turn trace=… outcome=… cost_usd=…` (no message
  text or user id). In the portal: Container App → Log stream, or Log Analytics:
  `ContainerAppConsoleLogs_CL | where Log_s has "support_agent.turns"`.
- **Turn the chat off:** clear `SupportChat__AgentUrl` on the shop. The widget disappears and nothing else changes.
- **Cold starts:** after idle the app scales to zero, so the first message takes a few seconds (the widget waits
  up to two minutes). Conversations are in memory and end when it scales down; the widget then starts a new one
  and says so.
- **Change a cap:** `az containerapp update -g shop-agent-rg -n shopagent-app --set-env-vars SUPPORT_AGENT_DAILY_BUDGET_USD=1.0`.
- **Rotate the API key:** `az containerapp secret set -g shop-agent-rg -n shopagent-app --secrets anthropic-api-key=<new>`, then restart the revision.

## Running it locally

```bash
# shop, with the widget pointing at a local agent
SupportChat__AgentUrl=http://localhost:8000 dotnet run --project ShoppingApp
# agent (from agent/), allowing the shop's origin (dotnet run's default profile: http://localhost:5243)
SUPPORT_AGENT_ALLOWED_ORIGINS='["http://localhost:5243"]' SUPPORT_AGENT_SHOP_BASE_URL=http://localhost:5243 \
  .venv/Scripts/python -m uvicorn support_agent.app:app --port 8000
```

Or the container: `docker build -t support-agent agent && docker run -p 8000:8000 -e … support-agent`.
