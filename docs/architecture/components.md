# Components

What is inside the shop, the agent, the eval harness and the deployment.
Part of the [architecture docs](README.md).

## The shop

Two sets of controllers share one set of services. The web pages identify the customer by cookie and the agent API by
token, but both pass a user id to the same business rules.

```mermaid
%%{init: {"flowchart": {"curve": "linear", "wrappingWidth": 320}}}%%
flowchart TB
    browser["Browser"] --> web
    agent["Support agent"] --> api

    subgraph web["Web pages: cookie sign-in"]
        mvc["MVC controllers,<br/>AgentTokenController"]
    end
    subgraph api["Agent API: bearer token"]
        agentctl["AgentOrdersController,<br/>AgentSupportController"]
    end

    web --> webonly
    web --> shared
    api --> shared
    api --> agentonly

    subgraph webonly["Services: web only"]
        w["Catalog, cart, addresses,<br/>guest accounts, agent tokens"]
    end
    subgraph shared["Services: used by both"]
        b["Orders, returns,<br/>tickets, policies"]
    end
    subgraph agentonly["Services: agent only"]
        a["Refunds"]
    end

    webonly --> ctx
    shared --> ctx
    agentonly --> ctx
    ctx["ApplicationDbContext (EF Core)"] --> db[("SQL Server<br/>or SQLite")]
```

Who calls which service:

| Service | Web pages | Agent API | Eval reset |
|---|:-:|:-:|:-:|
| `CatalogService`, `ShoppingCartService`, `AddressService` | ✓ | | |
| `OrderService` | ✓ | ✓ | |
| `ReturnService` | ✓ | ✓ | |
| `SupportTicketService` | ✓ | ✓ | |
| `PolicyDocumentProvider` (reads `Policies/*.md`, not the database) | ✓ | ✓ | |
| `RefundService` | | ✓ | |
| `GuestAccountService`, `AgentTokenService` | ✓ | | ✓ |

Services rarely call each other. The exception is `OrderService`, which reads the cart at checkout and runs
`FulfillmentSimulator` before reading orders. `EvalController` needs a secret key and never runs in Production.

`RefundService` is reached only through the agent API. Web customers can cancel an order or open a return, but the
site has no page for requesting a refund.

| Service | Responsibility |
|---|---|
| [OrderService](../../ShoppingApp/Services/OrderService.cs) | List and read orders, checkout, cancel with refund |
| [ReturnService](../../ShoppingApp/Services/ReturnService.cs) | Decide which lines can be returned, open returns |
| [RefundService](../../ShoppingApp/Services/RefundService.cs) | Limit and record refunds |
| [SupportTicketService](../../ShoppingApp/Services/SupportTicketService.cs) | Tickets for a person to handle |
| [ShoppingCartService](../../ShoppingApp/Services/ShoppingCartService.cs), [CatalogService](../../ShoppingApp/Services/CatalogService.cs), [AddressService](../../ShoppingApp/Services/AddressService.cs) | Cart, product search, addresses |
| [FulfillmentSimulator](../../ShoppingApp/Services/FulfillmentSimulator.cs) | Pretends to be the warehouse; runs when orders are read |
| [GuestAccountService](../../ShoppingApp/Services/GuestAccountService.cs) | Creates seeded demo accounts, deletes those older than 24 hours |
| [AgentTokenService](../../ShoppingApp/Services/AgentTokenService.cs) | Signs the 15-minute token the agent uses |
| [Idempotency.cs](../../ShoppingApp/Services/Idempotency.cs) | Request fingerprints, and `DbRetry` for lost races |

### The agent API

This is the whole contract between the two programs. DTOs are in [AgentDtos.cs](../../ShoppingApp/Api/AgentDtos.cs).

| Endpoint, under `/api/agent` | Client method | Changes data |
|---|---|---|
| `GET /orders`, `GET /orders/{id}` | `list_orders`, `get_order` | No |
| `GET /orders/{id}/return-eligibility` | `get_return_eligibility` | No |
| `GET /policies`, `GET /policies/{slug}` | `list_policies`, `get_policy` | No |
| `GET /tickets` | `list_tickets` | No |
| `POST /orders/{id}/cancel` | `cancel_order` | Yes; safe to repeat |
| `POST /orders/{id}/returns` | `create_return` | Yes; needs `Idempotency-Key` |
| `POST /orders/{id}/refunds` | `request_refund` | Yes; needs `Idempotency-Key` |
| `POST /tickets` | `create_ticket` | Yes; needs `Idempotency-Key` |

`POST /api/agent/token` is different: the *browser* calls it, with its cookie, to get the token.

"No" means nothing the customer asked for changes. Reading orders can still move simulated orders along.

## The agent

Each box lists the modules that do that job.

```mermaid
%%{init: {"flowchart": {"curve": "linear", "wrappingWidth": 320}}}%%
flowchart TB
    widget["Chat widget"] --> entry

    subgraph entry["1. Let the message in"]
        app["app.py: endpoints<br/>limits.py: rate limits, budget<br/>conversation.py: history"]
    end

    entry --> orch["2. orchestrator.py<br/>runs one turn"]

    orch --> think
    orch --> act
    orch --> record

    subgraph think["Decide"]
        t["router.py: topic, yes or no<br/>specialists.py: prompts, tool sets<br/>llm/: model providers"]
    end
    subgraph act["Act"]
        c["tools.py: runs tool calls<br/>guard.py: policy check<br/>actions.py: prepare, perform<br/>shop_client.py: HTTP, retries"]
    end
    subgraph record["Record"]
        r["tracing.py: steps and cost<br/>limits.py: charges the budget"]
    end

    think --> claude["Claude API"]
    act --> shop["Shop /api/agent"]
```

| Module | Responsibility |
|---|---|
| [app.py](../../agent/src/support_agent/app.py) | Starts a conversation, takes a message, takes a Confirm or Decline |
| [orchestrator.py](../../agent/src/support_agent/orchestrator.py) | The turn: settle a pending action, call the model and tools in a loop, reply or escalate |
| [router.py](../../agent/src/support_agent/router.py) | Picks a specialist, and reads whether a message accepts a proposal |
| [specialists.py](../../agent/src/support_agent/specialists.py) | One prompt and tool list per role |
| [tools.py](../../agent/src/support_agent/tools.py) | Ten tools: six lookups, three actions that only *propose*, and escalation |
| [actions.py](../../agent/src/support_agent/actions.py) | Validates arguments, reads fresh data, performs confirmed actions |
| [guard.py](../../agent/src/support_agent/guard.py) | Pure function: is this action within policy? |
| [shop_client.py](../../agent/src/support_agent/shop_client.py) | Retries 429, 5xx and network errors, up to 4 attempts with the same key |
| [llm/](../../agent/src/support_agent/llm) | One `LLMProvider` interface: `AnthropicProvider` (live), `CachingProvider` (record and replay) and `ScriptedProvider` (tests) |
| [config.py](../../agent/src/support_agent/config.py) | `AgentConfig` (behaviour, varied by evals) and `Settings` (deployment) |

### Single and multi-agent mode

`AgentConfig.orchestration` chooses between two set-ups that share all other code:

| | `single` (default) | `multi` |
|---|---|---|
| Who answers | One generalist with all ten tools | `orders`, `returns`, `general` or `handoff`, each with fewer tools |
| Router model call | Only when a proposal is pending and the answer isn't a plain yes or no | On every message except a plain yes or no to a proposal |

`single` became the default because it was cheaper and faster with no measurable loss in quality
([results](../evals.md)).

## The eval harness

The harness imports the agent and runs it in-process, but talks to a real, running shop. This is the path for `run`,
`compare` and `smoke`:

```mermaid
%%{init: {"flowchart": {"curve": "linear", "wrappingWidth": 320}}}%%
flowchart TB
    data["<b>agent/evals</b><br/>scenarios, recordings,<br/>variants"] --> cli["__main__.py<br/>run, compare, smoke"]
    cli --> runner["runner.py<br/>one trial per scenario"]

    runner --> talk
    runner --> grade

    subgraph talk["1. Hold the conversation"]
        t["customer.py: plays the customer<br/>SupportAgent: the real agent code<br/>world.py: new customer, snapshots"]
    end
    subgraph grade["2. Grade it"]
        g["graders.py: state and steps<br/>judge.py: a model reads the replies"]
    end

    talk --> shop["Running shop"]
    grade --> report["metrics.py, report.py, compare.py<br/>pass rates, cost, comparison"]
```

`probes` skips the runner: `probes.py` plays 12 policy-breaking proposals from `guard_probes.yaml` through the agent,
with the guard on and then off.

| Command | Model calls | Purpose |
|---|---|---|
| `run` | Live | How often does the agent pass? |
| `compare` | Live | Is one configuration better than another? |
| `smoke` | Replayed from `recordings/` | Did a change alter what the model sees? Runs on every pull request with code changes |
| `probes` | None (scripted bad model) | What does the policy guard stop? Runs with `smoke` |

## Environments

| | Local | Tests | Evals | Production |
|---|---|---|---|---|
| Shop database | SQLite file | In-memory SQLite | SQLite file | Azure SQL |
| Schema from | `EnsureCreated` | `EnsureCreated` | `EnsureCreated` | Migrations at startup |
| Clock | Real | Fake in service tests | Real for `run`, fixed for `smoke` and `probes` | Real |
| Model | Claude | Scripted | Claude or recordings | Claude |
| `/api/eval/*` | Off unless enabled | On where tested | On | Always off |

The agent's Azure resources are defined in [agent.bicep](../../infra/agent.bicep): a container app that scales between
zero and one replica, Log Analytics, and a file share for the budget ledger. One replica is a hard limit, because
conversations and rate limits live in that process. The shop's App Service and database are not defined in the
repository.
