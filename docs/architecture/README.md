# Architecture

A map of this repository: what lives in it, how the parts fit together, and what happens when it runs.
Written from the code in December 2026.

| Document | Answers |
|---|---|
| This page | What are the parts, where do they live, and where should I start reading? |
| [entities.md](entities.md) | What data exists, how is it related, and which states can it be in? |
| [components.md](components.md) | What is inside each part, and what depends on what? |
| [control-flow.md](control-flow.md) | What happens, step by step, for a checkout, a chat message, an eval or a deployment? |

Already documented elsewhere: [evals.md](../evals.md) (running evals, results) and
[deploy-agent.md](../deploy-agent.md) (Azure setup, costs).

## The system in one picture

The repository holds two programs that are deployed separately, and an eval harness that tests them together.

```mermaid
flowchart LR
    subgraph browser["Customer's browser"]
        pages["Shop pages"]
        widget["Chat widget<br/>support-chat.js"]
    end

    subgraph azure["Azure"]
        shop["Shop<br/>ASP.NET Core 10 MVC<br/><i>App Service, Windows</i>"]
        agent["Support agent<br/>Python 3.12, FastAPI<br/><i>Container Apps, Linux</i>"]
        db[("Azure SQL")]
        share[("File share<br/>budget ledger")]
    end

    claude["Claude API"]
    evals["Eval harness<br/><i>developer machine or CI</i>"]

    pages -- "cookie" --> shop
    widget -- "cookie: get a token" --> shop
    widget -- "token + message" --> agent
    agent -- "token: /api/agent/*" --> shop
    agent -- "prompts, tool results" --> claude
    shop --> db
    agent --> share
    evals -. "runs the agent code in-process" .-> agent
    evals -. "/api/eval/reset, /api/agent/*" .-> shop
```

Three facts explain most of the design:

1. **The shop owns the data and the rules.** The agent has no database access. It calls the shop's API with a
   15-minute token that names one customer, so it can only reach that customer's records.
2. **The model proposes and code acts.** A cancellation, return or refund runs only after a policy check, the
   customer's confirmation and a second policy check.
3. **The agent is optional.** Without `SupportChat:AgentUrl` the widget isn't rendered and the shop works as usual.

## What lives where

```text
ECommerceApp/
├── ShoppingApp/              The shop (C#)
│   ├── Program.cs            Startup: services, middleware order, routes
│   ├── Controllers/          MVC pages; thin, they call services
│   ├── Areas/Identity/       Login, registration and account pages
│   ├── Views/, ViewModels/   Razor pages and the models they bind
│   ├── Services/             Business rules and authorization
│   ├── Api/                  JSON API for the agent, token endpoint, eval reset
│   ├── Models/               Database entities and enums
│   ├── Data/                 DbContext, startup migration, catalog seed
│   │   └── Worlds/           Sample order histories for demo and eval customers
│   ├── Policies/             Policy texts, read by customers and by the agent
│   ├── Migrations/           SQL Server schema history
│   └── wwwroot/              CSS and JavaScript, including the chat widget
├── ShoppingApp.Tests/        xUnit: services on in-memory SQLite, HTTP tests
├── agent/                    The support agent (Python)
│   ├── src/support_agent/    The service
│   │   ├── llm/              Model providers, record/replay cache, prices
│   │   └── evals/            The eval harness
│   ├── evals/                Eval data: scenarios, probes, variants, recordings
│   ├── tests/                pytest, with a fake shop and a scripted model
│   ├── scripts/              Manual checks against a running shop
│   └── Dockerfile
├── infra/agent.bicep         Azure resources for the agent
├── .github/workflows/        One pipeline: build, test, replay evals, deploy
└── docs/
```

## Where to start reading

| To understand | Read, in this order |
|---|---|
| The agent | [orchestrator.py](../../agent/src/support_agent/orchestrator.py) (`_turn`), [tools.py](../../agent/src/support_agent/tools.py), [guard.py](../../agent/src/support_agent/guard.py) |
| The shop's rules | [OrderService.cs](../../ShoppingApp/Services/OrderService.cs), [ReturnService.cs](../../ShoppingApp/Services/ReturnService.cs), [RefundService.cs](../../ShoppingApp/Services/RefundService.cs) |
| The boundary between them | [AgentOrdersController.cs](../../ShoppingApp/Api/AgentOrdersController.cs), [shop_client.py](../../agent/src/support_agent/shop_client.py) |
| The evals | [runner.py](../../agent/src/support_agent/evals/runner.py) (`run_trial`), then any file in [scenarios](../../agent/evals/scenarios) |
| Startup and wiring | [Program.cs](../../ShoppingApp/Program.cs), [app.py](../../agent/src/support_agent/app.py) (`create_app`) |

## Missing on purpose

**There is no staff side.** Nothing approves a `PendingApproval` refund, marks a return as received, or resolves a
ticket. Those records keep their first status.
