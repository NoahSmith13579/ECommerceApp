# Control flow

What happens at run time, from a page request to a deployment. Part of the [architecture docs](README.md).

1. [A request to the shop](#1-a-request-to-the-shop)
2. [Checkout](#2-checkout)
3. [Opening the chat and sending a message](#3-opening-the-chat-and-sending-a-message)
4. [Inside one agent turn](#4-inside-one-agent-turn)
5. [Carrying out an action](#5-carrying-out-an-action)
6. [When something goes wrong](#6-when-something-goes-wrong)
7. [An eval trial](#7-an-eval-trial)
8. [From commit to production](#8-from-commit-to-production)

## 1. A request to the shop

At startup, [Program.cs](../../ShoppingApp/Program.cs) registers services, updates the database schema and seeds the
catalog. Each request then takes this path:

```mermaid
flowchart LR
    req["Request"] --> err["Error handling"] --> static["HTTPS,<br/>static files"] --> auth["Authentication,<br/>authorization"] --> rate["Rate limit"] --> ctl["Controller"] --> svc["Service<br/>(user id)"] --> ef["EF Core"] --> db[("Database")]
```

- **Who are you?** Pages accept only the sign-in cookie. `/api/agent/*` accepts only the agent token.
- **What may you see?** Services answer this by filtering every query by user id. Another customer's order looks the
  same as one that doesn't exist.
- **Is the database asleep?** Azure SQL pauses when idle. Until it is back,
  [DatabaseWakingUpMiddleware](../../ShoppingApp/Data/DatabaseWakingUpMiddleware.cs) answers 503 with a page that
  reloads itself, or a JSON error that the agent retries.
- **Rate limits** cover two things: demo accounts (10 per hour per IP) and the agent API (40 calls per minute per
  user).

## 2. Checkout

This shows the pattern every creating action follows: a key, a check, and one atomic save.

```mermaid
sequenceDiagram
    actor C as Customer
    participant O as OrderViewModelController
    participant S as OrderService
    participant D as Database

    C->>O: Open checkout
    O-->>C: Form with a new idempotency key
    C->>O: Submit
    O->>S: PlaceOrderAsync(user, address, key)
    S->>D: Is there an order with this key?
    alt Repeat of the same request
        S-->>O: The first order
    else New request
        S->>D: Is the address the customer's? What is in the cart?
        S->>D: Save the order and empty the cart, in one transaction
        S-->>O: The new order
    end
    O-->>C: Success page
```

If two identical submissions race, the unique index rejects one. `DbRetry` runs it again, and it finds the first
order. After that nothing runs in the background: the order moves along the next time the customer's orders are read
([order life cycle](entities.md#order)).

## 3. Opening the chat and sending a message

```mermaid
sequenceDiagram
    actor C as Customer
    participant W as Chat widget
    participant S as Shop
    participant A as Agent
    participant M as Claude

    C->>W: "Cancel my frisbee order"
    W->>S: POST /api/agent/token (cookie, antiforgery)
    S-->>W: Token for this customer, 15 minutes
    W->>A: POST /conversations (token)
    A->>S: Is the token valid?
    A-->>W: Conversation id
    W->>A: POST /conversations/{id}/messages
    Note over A: Rate limits, budget, ownership
    A->>S: Is the token valid?
    loop Until the model replies in text
        A->>M: Prompt, history, tool results
        M-->>A: Tool calls
        A->>S: Look up orders, policies
        S-->>A: This customer's data
    end
    M-->>A: Final reply
    A-->>W: Reply and proposed action
    W-->>C: Reply with Confirm and Decline
```

The widget calls the agent directly; chat messages don't pass through the shop. It keeps the token in memory only and
gets a new one shortly before it expires, or when the agent refuses it.

The agent checks each message in this order, cheapest first: IP limit (30 per minute), user limit (8 messages per
minute), service budget ($2 per day), user budget ($0.10 per day), conversation owner, conversation length (40 turns),
and finally the token, which it verifies by calling the shop. These are the defaults in
[config.py](../../agent/src/support_agent/config.py).

## 4. Inside one agent turn

`SupportAgent._turn` in [orchestrator.py](../../agent/src/support_agent/orchestrator.py):

```mermaid
flowchart TD
    start(["Message, or a Confirm/Decline press"]) --> route["Route: which specialist?<br/>Does it answer a proposal?"]
    route --> pending{"Proposal<br/>pending?"}
    pending -- "no" --> model
    pending -- "yes: confirmed" --> exec["Check again and carry out"]
    pending -- "yes: declined or<br/>not answered" --> drop["Drop it"]
    exec --> note["Tell the model<br/>what happened"]
    drop --> note
    note --> model["Call the model"]

    model --> kind{"What came back?"}
    kind -- "text" --> reply["Reply"]
    kind -- "refusal" --> fixed["Fixed refusal reply"]
    kind -- "tool calls" --> tool{"Which tool?"}
    tool -- "lookup" --> read["Read from the shop"]
    tool -- "action" --> guard{"Guard<br/>allows it?"}
    tool -- "escalate" --> ticket["Open a ticket"]
    guard -- "yes" --> propose["Store as the<br/>pending action"]
    guard -- "no" --> blocked["Tell the model why"]
    read & propose & blocked & ticket --> limit{"8 model calls, or<br/>3 blocked actions?"}
    limit -- "no" --> model
    limit -- "yes" --> auto["Escalate with a ticket"]

    reply & fixed & auto --> done(["Save history, write trace,<br/>charge budget"])
```

- **Routing is usually free.** In the default single-agent mode there is nothing to choose. A button press or a plain
  "yes" or "no" is recognised without a model call.
- **A blocked action** is a cancellation, return or refund that the model asked for and the policy guard rejected, such
  as cancelling an order that has shipped. Nothing changes in the shop and the customer sees no Confirm button. The
  model is told which rule it broke, so it can explain or try something allowed. After three blocks in one turn, the
  agent stops trying and opens a ticket.
- **A proposal lasts one turn.** If the customer changes the subject, it is dropped, so a later "yes" can't trigger it.
- **Each turn ends with one outcome:** `answered`, `awaiting_confirmation`, `action_completed`, `escalated` or `error`.

## 5. Carrying out an action

Continuing the example, across two turns:

```mermaid
sequenceDiagram
    actor C as Customer
    participant M as Claude
    participant A as Agent code
    participant G as Guard
    participant S as Shop

    rect rgba(120, 150, 200, 0.15)
        Note over C,S: Turn 1: propose
        M->>A: cancel_order(order 5)
        A->>S: Read the order
        A->>G: Within policy?
        G-->>A: Yes
        Note over A: Store the pending action<br/>with its idempotency key
        A-->>M: Awaiting confirmation, not done yet
        M-->>C: "Shall I cancel it?" with Confirm and Decline
    end

    rect rgba(120, 200, 150, 0.15)
        Note over C,S: Turn 2: confirm
        C->>A: Confirm
        A->>S: Read the order again
        A->>G: Still within policy?
        G-->>A: Yes
        A->>S: POST /orders/5/cancel
        Note over S: Apply the shop's own rules,<br/>save, record source Agent
        S-->>A: Cancelled, refund issued
        A->>M: It was carried out, here is the result
        M-->>C: "Done, $X is on its way back"
    end
```

The model takes no part in the second turn until the action is over. It only words the result.

Each layer stops something the others might not:

| Layer | Stops |
|---|---|
| Tool arguments validated | Malformed requests |
| Policy guard, when proposed | Breaking policy, whether the model misreads it or the customer argues |
| Customer confirmation | Actions the customer didn't want |
| Policy guard, on fresh data | An order that shipped in the meantime |
| Shop services | Another customer's order, or refunding more than was paid, even if the agent is wrong |
| Unique indexes and the order version | Duplicates and simultaneous changes |

The guard and the shop overlap but aren't the same. The shop always protects its hard limits. Some published policy is
enforced *only* by the guard, such as not refunding a changed-mind return before the item is back. With the guard off,
6 of the 12 policy-breaking probes go through ([evals.md](../evals.md)).

## 6. When something goes wrong

| Problem | What the agent does | What the customer sees |
|---|---|---|
| Shop returns 429 or 5xx, or can't be reached | Retries up to 4 times with increasing waits | "I can't reach our order system"; a pending proposal is kept |
| Shop refuses a request (4xx) | Gives the error to the model | An explanation in the reply |
| Token expired | Undoes the turn and returns 401 | Nothing: the widget gets a new token and sends again |
| Model unavailable | Opens a ticket | The ticket number |
| Model stuck (8 model calls, or 3 [blocked actions](#4-inside-one-agent-turn)) | Opens a ticket | The ticket number |
| Rate limit or budget reached | Refuses with 429 or 503 before calling the model | A message to wait, or to open a ticket |
| Conversation lost or too long | Returns 404 or 409 | A notice, then the widget starts a new conversation |

Retrying is safe because returns, refunds and tickets repeat the same idempotency key, and cancelling twice has no
further effect.

## 7. An eval trial

`run_trial` in [runner.py](../../agent/src/support_agent/evals/runner.py):

```mermaid
sequenceDiagram
    participant R as Runner
    participant S as Shop
    participant C as Customer (script or model)
    participant A as SupportAgent
    participant G as Graders

    R->>S: POST /api/eval/reset
    S-->>R: New customer, sample orders, token
    R->>S: Snapshot of orders and tickets
    loop Until the customer is done
        R->>C: The chat so far
        C-->>R: A message, Confirm or Decline
        R->>A: One turn
        A->>S: Lookups and actions
        A-->>R: Reply and trace
    end
    R->>S: Snapshot again
    R->>G: State: did exactly the right things change?
    R->>G: Trajectory: were the right steps taken?
    R->>G: Judge: were the replies true?
    G-->>R: Passes only if all three pass
```

**Replay (`smoke`)** runs the same trial with recorded model responses. A response is found by a hash of the entire
request, so the shop must return exactly the same data each time. That is why the shop has an `eval-fixed` profile
with a stopped clock and a database wiped for each scenario. Any change to a prompt, tool, policy text or API response
changes the hash, and the replay fails until the conversation is recorded again.

## 8. From commit to production

[One workflow](../../.github/workflows/master_ecommerceshoppingapp.yml) runs on pull requests and on `master`:

```mermaid
flowchart LR
    build["build<br/>.NET build and tests"]
    agent["agent<br/>lint, types, pytest"]
    smoke["agent-smoke<br/>replay evals, guard probes"]
    image["agent-image<br/>build the container"]
    deploy["deploy<br/>shop to App Service"]
    deployagent["deploy-agent<br/>agent to Container Apps"]

    build --> deploy
    smoke --> deploy
    agent --> image
    smoke --> image
    image --> deployagent

    classDef master stroke-dasharray: 5 5
    class deploy,deployagent master
```

- Dashed jobs run only on `master`. The container image is built on every run but pushed only from `master`.
- `deploy-agent` also needs the repository variable `AGENT_CONTAINER_APP`.
- The two deployments are independent, so for a short time the new shop can run with the old agent, or the reverse.
  Changes to the agent API should work with both versions.
- Changes that touch only `docs/`, `README.md`, `CLAUDE.md` or `LICENSE` skip the workflow. `Policies/*.md` doesn't,
  because the agent reads those files.
