# CLAUDE.md

ASP.NET Core 10 (net10.0) MVC shop (Identity + optional Google login, EF Core) deployed to Azure App Service.
It is being extended into a portfolio project: a Python customer-support agent layer plus an
evaluation harness that measures it. The roadmap is at the bottom.

## Layout

- `ShoppingApp/` – the web app
  - `Controllers/` – thin MVC controllers; they get the user id and call a service
  - `Services/` – business logic: cart, orders (checkout, cancel), returns, refunds, support tickets,
    catalog, addresses, `FulfillmentSimulator`, `GuestAccountService` (demo accounts), `ShopPolicy`
    (policy numbers), `Idempotency.cs` (keys + `DbRetry`), `PolicyDocumentProvider`
  - `Api/` – the agent API: `/api/agent/*` tool controllers (`AgentApiControllerBase`), DTOs (the tool
    contract), the token handshake (`AgentTokenController`), `EvalController` (`/api/eval/reset`), `AgentApiSetup`
  - `Data/` – `ApplicationDbContext`, `DatabaseSetup.cs` (provider choice, migrate/seed at startup), `SeedData.cs` (catalog)
  - `Data/Worlds/` – deterministic seed histories: `OrderHistoryBuilder` (place/ship/scan/deliver/return/refund
    primitives relative to a fixed `now`), `DemoCustomerHistory` (one order per support situation) and
    `FixedWorld` (wipes the SQLite database so replayed evals see the same ids)
  - `Policies/*.md` – customer-facing policy documents (served on `/Help`, read by the agent later)
  - Chat widget: `Views/Shared/_SupportChat.cshtml` (in `_Layout`; rendered only when `SupportChat:AgentUrl` is
    set, `SupportChatOptions`) + `wwwroot/js/support-chat.js` (vanilla JS: token from `/api/agent/token`, kept in
    memory; transcript in `sessionStorage` per user; agent text rendered as text only) + `wwwroot/css/support-chat.css`
  - `Migrations/` – EF migrations, **SQL Server only**
- `ShoppingApp.Tests/` – xUnit: service/domain tests on in-memory SQLite with `FakeTimeProvider`
  (`TestServices`), HTTP tests via `WebApplicationFactory` (`ShoppingAppFactory`)
- `agent/` – Python 3.12 support-agent service (`src/support_agent/`): `shop_client.py` (async client for
  `/api/agent/*`: retries 429/5xx/network with backoff + full jitter + Retry-After, same `Idempotency-Key` on
  every attempt; typed `ShopApiError`/`ShopAuthError`/`ShopUnavailableError`), `config.py` (env `SUPPORT_AGENT_*`;
  `AgentConfig` = what evals vary: orchestration single (default)/multi, guard on/off, models, effort, limits), `app.py` (FastAPI:
  `/conversations`, `/messages`, `/actions/{id}` confirm/decline; the browser's shop token per request, never stored)
  - `llm/` – provider-neutral `messages.py`, `LLMProvider` protocol, `AnthropicProvider` (official SDK),
    `ScriptedProvider` (tests/offline), `CachingProvider` record/replay (`off`/`record`/`replay`), `pricing.py`
  - `orchestrator.py` (`SupportAgent`: one turn = settle pending action → `router.py` → specialist tool loop →
    reply; auto-escalates on step limit, repeated guard blocks or LLM failure), `specialists.py` (prompt + tool
    subset each; `generalist` = single-agent mode), `tools.py` (tool specs + `ToolRunner`), `actions.py`
    (action args, summaries, execution), `guard.py` (policy guard, pure function), `conversation.py` (in-memory
    store, pending action, one ticket per conversation), `tracing.py` (`TurnTrace` spans + cost → JSONL),
    `limits.py` (sliding-window rate limits per IP/user, daily USD `BudgetLedger` charged from each trace by
    `BudgetingSink`, optionally saved to a file; `LoggingTraceSink`: one log line per turn)
  - `evals/` (package `support_agent.evals`) – eval harness: `scenario.py` (YAML model; `{situation}` /
    `{other:situation}` placeholders), `world.py` (fresh customer per trial via `/api/eval/reset`, snapshots, state
    diff), `customer.py` (scripted or simulated customer; presses Confirm/Decline like the widget), `graders.py`
    (state + trajectory, incl. the confirmation invariant), `judge.py` (LLM judge on a transcript annotated with
    lookups/actions), `runner.py` (trials, concurrency, `--max-cost` cap), `metrics.py` (pass@1, pass^k, pass@k,
    cost, latency), `report.py`, `recording.py` + `smoke.py` (replayed conversations), `compare.py` (variants vs a
    baseline, paired bootstrap), `probes.py` (guard on/off with a scripted bad model); scenarios in `agent/evals/scenarios/*.yaml`, variants in
    `agent/evals/comparisons.yaml`, probes in `agent/evals/guard_probes.yaml`, recordings in
    `agent/evals/recordings/` (committed), runs in `agent/evals/results/` (ignored). Guide: `docs/evals.md`
  - `Dockerfile` – the service image (non-root, one worker: limits and conversations are per process)
  - Tests in `agent/tests` use `httpx.MockTransport` (`fake_shop.py`) and `ScriptedProvider`, never a live shop
    or model; `scripts/smoke_live.py` drives a running shop, `scripts/chat_live.py` chats with it via a real model.
  CI runs ruff (default rules, pinned minor), pyright and pytest.
- `infra/agent.bicep` – Azure Container Apps for the agent (scale 0–1, Log Analytics, file share for the budget
  ledger); `docs/deploy-agent.md` – one-time setup, costs, spend caps, operating it
- `.github/workflows/master_ecommerceshoppingapp.yml` – .NET build + test and agent lint/types/pytest on PRs and
  pushes; `agent-smoke` replays the recorded evals and guard probes against the shop (no credentials; deploys
  need it); `agent-image` builds the container (and checks the Bicep) on every run, pushes to GHCR from `master`;
  deploys to Azure only from `master` (`deploy-agent` only when the repo variable `AGENT_CONTAINER_APP` is set)

## Commands

Run from the repo root unless noted (Windows; Git Bash or PowerShell both work).

```bash
dotnet build ShoppingApp.sln
dotnet test ShoppingApp.sln
dotnet run --project ShoppingApp            # Development env → SQLite file ShoppingApp/shoppingapp.dev.db
cd ShoppingApp && dotnet tool restore       # once, for dotnet-ef
cd ShoppingApp && dotnet ef migrations add <Name>   # always generates SQL Server migrations
```

Agent service (from `agent/`; Python 3.12 via the `py` launcher on Windows):

```bash
py -3.12 -m venv .venv && .venv/Scripts/python -m pip install -e ".[dev]"   # once
.venv/Scripts/python -m pytest -q
.venv/Scripts/ruff check . && .venv/Scripts/ruff format .
cd .. && agent/.venv/Scripts/pyright                                       # config: /pyrightconfig.json
.venv/Scripts/python -m uvicorn support_agent.app:app --reload --port 8000
.venv/Scripts/python -m support_agent.evals list                    # eval scenarios
.venv/Scripts/python -m support_agent.evals run [-k 3] [--tags adversarial] [--set orchestration=single]
.venv/Scripts/python -m support_agent.evals compare [--variants single no-guard]
dotnet run --project ../ShoppingApp --launch-profile eval-fixed      # the shop smoke and probes need (port 5098)
.venv/Scripts/python -m support_agent.evals smoke [--record]        # replay (free) / re-record what changed
.venv/Scripts/python -m support_agent.evals probes
```

**Recordings:** any change to what a model sees (prompts, tool specs, policy texts, agent API responses, seeds,
scenarios, judge/customer prompts, model or effort defaults) fails `agent-smoke` until `smoke --record` has been
run and the changed `evals/recordings/*.json` are committed. Everything the agent reads must stay deterministic
in the fixed world: take times from `TimeProvider`, give lists a stable order, no random values.

Eval runs need the shop started with `Eval__Enabled=true Eval__ApiKey=local-eval --urls http://localhost:5099`
(the CLI's defaults) and model credentials; a full k=1 run on Haiku costs about $0.06. New scenarios name only
seeded situations (a test checks); unlisted state changes fail a trial, so list allowed ones as `optional`.

Chat widget locally: run the shop with `SupportChat__AgentUrl=http://localhost:8000` and the agent with
`SUPPORT_AGENT_ALLOWED_ORIGINS='["http://localhost:5243"]'` and `SUPPORT_AGENT_SHOP_BASE_URL=http://localhost:5243`.

To drive the real shop from Python, run it with `Eval__Enabled=true` and `Eval__ApiKey=<any>`, then
`POST /api/eval/reset` with `X-Eval-Key` for a seeded customer and a token. Model calls need credentials
(`ant auth login` or `ANTHROPIC_API_KEY`); defaults are cheap (`claude-haiku-5-5`), and
`SUPPORT_AGENT_LLM_CACHE_MODE=record` avoids paying twice for an identical request.

Agent invariants: actions (cancel/return/refund) never run when the model calls them – they are guard-checked,
stored as the conversation's single pending action and run by code only after the customer confirms (guard
re-checked on fresh data, idempotency key fixed at proposal time). A proposal lives for one turn. New guard
rules get a test in `agent/tests/test_guard.py`; policy numbers stay out of the agent (it reads shop data and
`Policies/*.md` instead).

Prompt caching: text that varies by turn goes in `LLMRequest.turn_context`, never in `system`. The Anthropic provider
puts a cache breakpoint between them; anything variable before it makes every turn pay for the whole prompt again.

Serving limits (agent `app.py` `admit`): every POST passes the per-IP limit, then the token's user limit, then the
budget caps (429 `RateLimited`/`UserBudgetExhausted`, 503 `BudgetExhausted`, all with `Retry-After`), and a
conversation ends at `max_turns_per_conversation` (409 `ConversationTooLong`). Error `message`s are shown to
customers as they are by the widget. Budget caps count cost from `llm/pricing.py`, so `Settings` refuses a capped
model without a price. Client IP comes from `X-Forwarded-For` only with `trusted_proxy_hops` > 0 (1 on Container Apps).

Delete `ShoppingApp/shoppingapp.dev.db` to reset local data, and after any entity change (SQLite uses
`EnsureCreated`, which never alters an existing file). Locally, "Try the demo" on the home page gives a
seeded account.

## Database

- `Database:Provider` = `SqlServer` (default, production/Azure) or `Sqlite` (Development, tests, evals).
- SQL Server: schema comes from migrations, applied at startup (`MigrateAsync`).
- SQLite: schema comes from `EnsureCreated` – no migrations. Databases are disposable.
- `dotnet ef` always targets SQL Server (`EF.IsDesignTime` check in `DatabaseSetup.cs`). Don't add an
  `IDesignTimeDbContextFactory`: a context built outside DI loses Identity's 128-char key limit and
  produces bogus migrations.
- After changing entities: add a migration, then `dotnet ef migrations has-pending-model-changes` must
  report no changes. If `migrations add` was only a probe, also revert `ApplicationDbContextModelSnapshot.cs`.
- Azure SQL is serverless and auto-pauses; `DatabaseWakingUpMiddleware` returns a "waking up" 503 on
  `SqlException` or EF's `RetryLimitExceededException`; keep it after `UseExceptionHandler`.
  So: **no timers or background polling of the database** – it would keep the database awake and cost money.
  Time-based behaviour runs lazily on read (see `FulfillmentSimulator`).
- A new non-null enum/string column needs an explicit `defaultValue` in its migration for existing rows
  (EF scaffolds `""`, which does not parse as an enum).
- Enums are stored as strings (`ApplicationDbContext`): never rename an enum member.
- All `DateTime`s are UTC; the context marks values read from the database as `DateTimeKind.Utc`.

## Conventions

- **Authorization lives in the service layer.** Every service method that touches user data takes
  `userId` and filters by it; records belonging to another user behave as "not found" (null / false).
  Never load by id alone and check ownership afterwards in a controller.
- Controllers get the user id with `_userManager.GetUserId(User)`; never trust a `UserId` posted from a form.
- Controllers depend on service interfaces, never cast to concrete classes.
- Anything that changes state is a POST with `[ValidateAntiForgeryToken]` (no state changes on GET).
- Every authorization rule gets a test in `ShoppingApp.Tests/AuthorizationTests.cs` (signs in via
  the `X-Test-User` header; see `ShoppingAppFactory`).
- Google auth is only registered when `Authentication:Google:ClientId/ClientSecret` are configured
  (user secrets locally, app settings on Azure), so tests and evals run without secrets.
- Nullable warnings in Models/Views predate the upgrade; don't mass-fix them in unrelated changes.
- **Time:** inject `TimeProvider`; never call `DateTime.Now`/`UtcNow` in services. Tests use `FakeTimeProvider`.
- **Policy numbers** live only in `ShopPolicy`. `Policies/*.md` must state the same values
  (`PolicyDocumentTests`); change both together.
- **Idempotent actions.** Every service action that creates something (order, return, refund, ticket)
  takes an optional idempotency key: same key + same request returns the original row (`Replayed`),
  same key + different request returns `IdempotencyKeyReused`. Unique indexes back this up. State changes
  are naturally idempotent where possible (cancelling a cancelled order succeeds with `AlreadyCancelled`).
  Web forms generate a key per rendered form; the agent must send one per intended action.
  Keys only stop *repeats*; money rules must also hold for a new key or no key: an order is never refunded
  past its total, and a return is refunded at most once, up to the price of its items.
- **Retries.** Wrap read-decide-write units in `DbRetry.ExecuteAsync` (exponential backoff + jitter;
  retries optimistic-concurrency and unique-key conflicts on fresh data). Any write to an order or its
  refunds/returns/shipments must call `order.Touch()` (bumps the `Version` concurrency token).
  SQL Server transient errors are retried by EF's execution strategy; explicit transactions must run
  inside `Database.CreateExecutionStrategy().ExecuteAsync(...)`.
- Business rules return result records with an error enum (e.g. `RefundError.ExceedsRefundable`), not
  exceptions; these map 1:1 onto agent tool errors in Phase 2.
- **Agent API** (`/api/agent/*`): authenticated only by the agent bearer token (JWT, 15 min, `sub` = user id,
  `scope=agent`), never by cookies. The browser gets one from `POST /api/agent/token` (cookie + antiforgery).
  Controllers derive from `AgentApiControllerBase`, return DTOs from `Api/AgentDtos.cs` (never entities), and
  record `ActionSource.Agent`. Errors are `AgentError { error, message, details }`: 400 malformed, 404 not found
  (incl. other users' records), 409 key reused, 422 business rule, 429 rate limit, 503 database waking up.
  Creating calls require an `Idempotency-Key` header (201 new, 200 replay). `AgentApi:SigningKey` (base64, ≥32
  bytes) signs tokens; unset means a random key per process. `/api/eval/*` needs `Eval:Enabled` + `Eval:ApiKey`
  and never runs in Production.
- State-changing actions record an `ActionSource` (Customer, Agent, Staff, System) for audit and eval grading.

## Workflow

- One branch per roadmap phase (`phase-N-<name>`), merged to `master` through a PR.
- Merging to `master` deploys to the live Azure demo, which employers look at; keep `master` deployable.

## Roadmap (agent layer + eval harness)

Decisions: agent is a **separate Python 3.12 service** (FastAPI); **custom orchestration** (no agent
framework); **swappable LLM provider** interface; **minimal budget** (cheap models, record/replay cache,
deterministic graders first); authorization stays in .NET – the agent acts only with a short-lived
token for the signed-in user.

Hosting: the .NET app runs on a **Windows** App Service plan. The Python agent service must run on
**Linux** (Linux App Service plan or Azure Container Apps) – Python on App Service Windows retires
2027-03-31, and a Windows plan cannot host a Linux app, so it cannot share the existing plan.

0. Groundwork – .NET 10, service layer, ownership fixes, tests, CI, SQLite for dev/test. *(merged)*
1. Domain – order status/history, shipments + tracking, returns/refunds, support tickets, policy docs,
   deterministic seed "worlds", guest demo account, idempotency + retries. *(`phase-1-domain`)*
2. Agent API in .NET – user-scoped `/api/agent/*` JSON tools (idempotency key per mutating call),
   token handshake, Eval-only reset endpoint; the Python client retries 429/5xx/503 with backoff + jitter.
   *(`phase-2-agent-api`)*
3. Python agent service – provider interface + cache, triage router → specialists → policy guard,
   escalation, per-turn traces. *(`phase-3-agent-service`)*
4. Chat widget + Azure deployment of the agent service with rate limits and budget caps.
   *(`phase-4-chat-widget`)*
5. Eval harness – YAML scenarios, simulated customer, state/trajectory/LLM-judge graders,
   adversarial set, pass^k, cost/latency. *(`phase-5-eval-harness`)*
6. Comparisons (single vs multi-agent, guard on/off, models) + replayed smoke suite as a PR gate.
   *(`phase-6-comparisons`)*
