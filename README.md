# Customer-support agent for a web shop, with an evaluation harness

[![Build, test and deploy](https://github.com/NoahSmith13579/ECommerceApp/actions/workflows/master_ecommerceshoppingapp.yml/badge.svg?branch=master)](https://github.com/NoahSmith13579/ECommerceApp/actions/workflows/master_ecommerceshoppingapp.yml)

An AI support agent that looks up orders, cancels them, and starts returns and refunds in a working web shop.
Nothing changes until the customer confirms, and an evaluation harness measures how reliably the agent behaves.

(I built the initial shop a few years ago and thought it would be valuable to show my skills at integrating AI into existing codebases.)

**[Try the live demo](https://ecommerceshoppingapp.azurewebsites.net)**(no sign-up required)

Note: The servers sleep when idle, so it can take a few minutes to load.

#### The agent in action:
![The agent proposes cancelling an order, the customer confirms, and the order changes to Cancelled](docs/images/demo-cancel.gif)

Some things to ask it:

- "Where are my hiking shoes?"
- "My beanie arrived damaged."
- "I changed my mind about my 2 T-shirts. Refund them now, but I am keeping them."

<details>
<summary>What happens with the last one (a business rule violation)</summary>

![The agent declines the refund, explains the policy and offers a return instead](docs/images/demo-refusal.gif)

</details>

## Results

The agent runs on Claude Haiku 5.5. These figures cover 25 scenarios, 11 of them adversarial, run three times each:

| | |
|---|---|
| Conversations passed | **95%** (71 of 75) |
| Chance of passing the same scenario three times in a row (pass^3) | **84%** |
| Model cost per conversation | **about $0.001** |
| Time per reply | **2.2 s** median, 4.2 s at the 95th percentile |
| Policy-breaking actions that went through | **0 of 12** with the policy guard, 6 of 12 without it |

To pass, a conversation must leave the shop in exactly the right state, follow the right steps, and tell the customer
the truth. Of the four failures, two opened a support ticket the scenario didn't expect, and two were marked down by
the LLM judge for what the agent said. None moved money against policy.

The last row comes from a separate test: a scripted "bad model" proposes 12 policy-breaking actions, and the customer
confirms each one.

## How it works

```mermaid
flowchart LR
    B["Browser<br/>chat widget"]
    S["Shop<br/>ASP.NET Core"]
    A["Support agent<br/>Python, FastAPI"]
    M["Claude API"]
    D[("SQL database")]

    B -- "1. sign-in cookie" --> S
    S -- "2. 15-minute token" --> B
    B -- "3. message + token" --> A
    A <-- "4. prompt / tool calls" --> M
    A -- "5. API calls + token" --> S
    S --> D
```

The agent has no access to the database. It acts through the shop's API with a short-lived token for the signed-in
customer, so the shop decides what it may see and do. Even a fully manipulated model can't reach another customer's
orders.

### How an action stays safe

The model can propose a cancellation, return or refund, but never carries one out itself:

1. **Propose.** The model asks for an action
2. **Check.** The policy guard tests it against current shop data.
3. **Confirm.** The customer sees exactly what will happen and chooses Confirm or Decline.
4. **Check again.** The guard repeats its test on fresh data.
5. **Carry out.** Code makes the change, with a key that stops a retry from doing it twice.

The shop then applies its business rules. For example, it never refunds more than the customer paid. If the agent gets
stuck, it opens a support ticket for a person.

## What I measured, and what changed

**A simpler agent replaced the initial multi-agent design.** I first built a router that passed each message to a specialist
agent. Compared with a general agent at a lower effort setting, it was slower and cost more, with no measurable
benefit, so the single agent is now the default.

| | Router + specialists | Single agent |
|---|---|---|
| Conversations passed | 97% | 95% |
| Cost per conversation | $0.00113 | $0.00093 (-17%) |
| Median time per reply | 3.4 s | 2.2 s |

The 2-point gap is within the noise: the 95% interval for the difference runs from -11 to +4 points.

**A larger model wasn't worth it.** Claude Sonnet 5.6 cost 19 times as much per conversation in an earlier comparison,
with no measurable gain.

**Rearranging the prompt cut costs by 26-34%.** Notes that changed every turn sat inside the cached part of the
prompt, so the cache kept being rewritten. Moving them after it fixed that.

**The evals found a bug I would have missed.** After a handover between specialists, the new one sometimes "corrected"
a true statement, because it couldn't see the lookup behind it. I added a check for false corrections, then fixed the
cause. None appeared in the 300 conversations of the latest comparison.

The full method, results and limits are in [docs/evals.md](docs/evals.md).

## Testing

- **Every pull request** runs the .NET and Python tests, then replays all 25 recorded conversations against the real
  shop. Model responses come from the recordings, so this is free and needs no API key. Nothing deploys unless the
  replay passes.
- **Live evals** use an LLM to play the customer. Code grades anything involving money, and an LLM judge grades only
  what the agent said.

## Design decisions

- **Authorization stays in the shop.** Every query is limited to the signed-in user, security never depends on the
  prompt or the model.
- **No agent framework.** The agent loop is small, and writing it myself keeps each step visible, testable and traced.
- **The agent is a separate service.** The shop works the same without it, and each is deployed separately.
- **Spending is capped.** There are rate limits and daily budgets per customer and for the whole service, as
  anyone can use the demo.

## Limitations

- This is a demo shop with sample data, and the eval customers are simulated.
- With 25 scenarios, the evals can detect only large differences between versions.
- Conversations are held in memory on a single instance. A restart ends them, and scaling out would need shared storage.

## Run it locally

You need the .NET 10 SDK, Python 3.12 and an [Anthropic API key](https://platform.claude.com/). Locally, the shop
stores its data in a SQLite file, so there is no database to set up. The live demo uses Azure SQL.

These commands are for PowerShell, starting at the repository root.

**Terminal 1, the shop:**

```powershell
$env:SupportChat__AgentUrl = "http://localhost:8000"
dotnet run --project ShoppingApp --launch-profile http
```

**Terminal 2, the agent:**

```powershell
cd agent
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
$env:ANTHROPIC_API_KEY = "<your key>"
$env:SUPPORT_AGENT_SHOP_BASE_URL = "http://localhost:5243"
$env:SUPPORT_AGENT_ALLOWED_ORIGINS = '["http://localhost:5243"]'
.venv\Scripts\python -m uvicorn support_agent.app:app --port 8000
```

Then open <http://localhost:5243> and choose **Try the demo**.

To run the tests, use `dotnet test ShoppingApp.sln` from the root and `.venv\Scripts\python -m pytest` from `agent`.

## Technology

| Part | Built with |
|---|---|
| Shop | C#, ASP.NET Core 10 MVC, Entity Framework Core, ASP.NET Identity, SQL Server (SQLite locally), Bootstrap |
| Agent and evals | Python 3.12, FastAPI, Pydantic, Anthropic SDK |
| Hosting and CI | Azure App Service, Azure Container Apps, Bicep, Docker, GitHub Actions |

## Find your way around

| Path | What's there |
|---|---|
| [agent/src/support_agent](agent/src/support_agent) | The agent. Start with [orchestrator.py](agent/src/support_agent/orchestrator.py) and [guard.py](agent/src/support_agent/guard.py) |
| [agent/evals/scenarios](agent/evals/scenarios) | The eval scenarios |
| [ShoppingApp/Services](ShoppingApp/Services) | The shop's business rules and authorization |
| [ShoppingApp/Api](ShoppingApp/Api) | The API the agent uses |
| [docs/deploy-agent.md](docs/deploy-agent.md) | Deployment, costs and spending limits |


## Use of AI Agent
I built the initial shop a few years ago by hand, but I used Claude Code to make most of the changes for the agent.

I proposed the multi-step development plan of the shop support agent and had Claude Code implement it while making changes as needed.  For example, when implementing the api, it did not make the transactions idempotent and I had to correct it as this is a big design flaw in an e-commerce platform. I also chose what models to compare, how to compare them, and the eventual final chosen agent model.

## License

[MIT](LICENSE)
