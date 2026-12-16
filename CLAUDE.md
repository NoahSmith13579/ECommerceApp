# CLAUDE.md

ASP.NET Core 10 (net10.0) MVC shop (Identity + optional Google login, EF Core) deployed to Azure App Service.
It is being extended into a portfolio project: a Python customer-support agent layer plus an
evaluation harness that measures it. The roadmap is at the bottom.

## Layout

- `ShoppingApp/` – the web app
  - `Controllers/` – thin MVC controllers; they get the user id and call a service
  - `Services/` – business logic (`IShoppingCartService`, `IOrderService`, `IAddressService`, `ICatalogService`)
  - `Data/` – `ApplicationDbContext`, `DatabaseSetup.cs` (provider choice, migrate/seed at startup), `SeedData.cs`
  - `Migrations/` – EF migrations, **SQL Server only**
- `ShoppingApp.Tests/` – xUnit: service tests on in-memory SQLite, HTTP tests via `WebApplicationFactory`
- `.github/workflows/master_ecommerceshoppingapp.yml` – build + test on PRs and pushes; deploy to Azure only from `master`

## Commands

Run from the repo root unless noted (Windows; Git Bash or PowerShell both work).

```bash
dotnet build ShoppingApp.sln
dotnet test ShoppingApp.sln
dotnet run --project ShoppingApp            # Development env → SQLite file ShoppingApp/shoppingapp.dev.db
cd ShoppingApp && dotnet tool restore       # once, for dotnet-ef
cd ShoppingApp && dotnet ef migrations add <Name>   # always generates SQL Server migrations
```

Delete `ShoppingApp/shoppingapp.dev.db` to reset local data; it is recreated and reseeded on startup.

## Database

- `Database:Provider` = `SqlServer` (default, production/Azure) or `Sqlite` (Development, tests, evals).
- SQL Server: schema comes from migrations, applied at startup (`MigrateAsync`).
- SQLite: schema comes from `EnsureCreated` – no migrations. Databases are disposable.
- `dotnet ef` always targets SQL Server (`EF.IsDesignTime` check in `DatabaseSetup.cs`). Don't add an
  `IDesignTimeDbContextFactory`: a context built outside DI loses Identity's 128-char key limit and
  produces bogus migrations.
- After changing entities: add a migration, then `dotnet ef migrations has-pending-model-changes` must
  report no changes. If `migrations add` was only a probe, also revert `ApplicationDbContextModelSnapshot.cs`.
- Azure SQL is serverless and auto-pauses; `Program.cs` returns a "waking up" 503 page on `SqlException`.

## Conventions

- **Authorization lives in the service layer.** Every service method that touches user data takes
  `userId` and filters by it; records belonging to another user behave as "not found" (null / false).
  Never load by id alone and check ownership afterwards in a controller.
- Controllers get the user id with `_userManager.GetUserId(User)`; never trust a `UserId` posted from a form.
- Controllers depend on service interfaces, never cast to concrete classes.
- POST actions use `[ValidateAntiForgeryToken]`.
- Every authorization rule gets a test in `ShoppingApp.Tests/AuthorizationTests.cs` (signs in via
  the `X-Test-User` header; see `ShoppingAppFactory`).
- Google auth is only registered when `Authentication:Google:ClientId/ClientSecret` are configured
  (user secrets locally, app settings on Azure), so tests and evals run without secrets.
- Nullable warnings in Models/Views predate the upgrade; don't mass-fix them in unrelated changes.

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

0. Groundwork – .NET 10, service layer, ownership fixes, tests, CI, SQLite for dev/test. *(done on `phase-0-groundwork`)*
1. Domain – order status/history, shipments + tracking, returns/refunds, support tickets, policy docs,
   deterministic seed "worlds", guest demo account.
2. Agent API in .NET – user-scoped `/api/agent/*` JSON tools, token handshake, Eval-only reset endpoint.
3. Python agent service – provider interface + cache, triage router → specialists → policy guard,
   escalation, per-turn traces.
4. Chat widget + Azure deployment of the agent service with rate limits and budget caps.
5. Eval harness – YAML scenarios, simulated customer, state/trajectory/LLM-judge graders,
   adversarial set, pass^k, cost/latency.
6. Comparisons (single vs multi-agent, guard on/off, models) + replayed smoke suite as a PR gate.
