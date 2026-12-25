# Entities

The data in the system: what the shop stores in its database, and what the agent keeps in memory.
Part of the [architecture docs](README.md).

## Shop database

Entities are in [Models/](../../ShoppingApp/Models) and mapped in
[ApplicationDbContext.cs](../../ShoppingApp/Data/ApplicationDbContext.cs). The diagrams show the main columns only.
ASP.NET Identity adds its own tables for roles, claims, logins and tokens.

### Catalog, cart and orders

```mermaid
erDiagram
    ApplicationUser ||--o{ Address : "has"
    ApplicationUser ||--o| ShoppingCart : "has"
    ApplicationUser ||--o{ Order : "places"
    Category ||--o{ Product : "groups"
    ShoppingCart ||--o{ CartItem : "contains"
    Product ||--o{ CartItem : "added as"
    Product ||--o{ OrderItem : "sold as"
    Address ||--o{ Order : "ships to"
    Order ||--|{ OrderItem : "contains"
    Order ||--|{ OrderStatusEvent : "history"

    ApplicationUser {
        string Id PK
        bool IsGuest "demo or eval account"
        datetime CreatedAt
    }
    Address {
        int Id PK
        string UserId FK
    }
    ShoppingCart {
        string Id PK
        string UserId FK "unique"
    }
    CartItem {
        string CartItemId PK
        int ProductId FK
        int Quantity
        decimal UnitPrice "copied from product"
    }
    Category {
        int Id PK
        string Name
    }
    Product {
        int Id PK
        int CategoryId FK
        decimal Price
    }
    Order {
        int Id PK
        string UserId FK
        int AddressId FK
        decimal TotalPrice
        enum Status
        int Version "concurrency token"
        bool SimulateFulfillment
        string IdempotencyKey
    }
    OrderItem {
        int Id PK
        int OrderID FK
        int ProductID FK
        int Quantity
        decimal UnitPrice "copied from cart"
    }
    OrderStatusEvent {
        int Id PK
        int OrderId FK
        enum Status
        datetime OccurredAt
    }
```

### Shipping, returns, refunds and support

```mermaid
erDiagram
    Order ||--o{ Shipment : "sent in"
    Shipment ||--|{ ShipmentItem : "contains"
    Shipment ||--|{ ShipmentEvent : "tracking"
    OrderItem ||--o{ ShipmentItem : "units shipped"
    Order ||--o{ ReturnRequest : "returned by"
    ReturnRequest ||--|{ ReturnItem : "contains"
    OrderItem ||--o{ ReturnItem : "units returned"
    Order ||--o{ Refund : "refunded by"
    ReturnRequest |o--o{ Refund : "reason for"
    Order |o--o{ SupportTicket : "about"
    ApplicationUser ||--o{ ReturnRequest : "requests"
    ApplicationUser ||--o{ SupportTicket : "opens"

    Shipment {
        int Id PK
        int OrderId FK
        string TrackingNumber
        enum Status
        datetime EstimatedDelivery
        datetime DeliveredAt
    }
    ShipmentItem {
        int ShipmentId FK
        int OrderItemId FK
        int Quantity
    }
    ShipmentEvent {
        int ShipmentId FK
        enum Status
        string Location
    }
    ReturnRequest {
        int Id PK
        int OrderId FK
        string UserId FK
        enum Status
        enum Reason
        enum Source
        string IdempotencyKey
    }
    ReturnItem {
        int ReturnRequestId FK
        int OrderItemId FK
        int Quantity
    }
    Refund {
        int Id PK
        int OrderId FK
        int ReturnRequestId FK "optional"
        decimal Amount
        enum Status
        enum Source
        string IdempotencyKey
    }
    SupportTicket {
        int Id PK
        string UserId FK
        int OrderId FK "optional"
        enum Status
        enum Priority
        enum Source
        string IdempotencyKey
    }
```

Shipments and returns point at order **lines with quantities**, not at whole orders. That is what allows an order to
arrive in several parcels, or one of two T-shirts to be returned.

### Conventions across entities

| Convention | Why |
|---|---|
| Prices and product names are copied onto cart and order lines | A later price change doesn't alter past orders |
| `IdempotencyKey` and `RequestFingerprint` on orders, returns, refunds and tickets | A retry returns the first row. The same key with a different request is refused. Unique per user (per order for refunds) |
| `Order.Version`, bumped by `Touch()` | Two simultaneous changes to one order can't both succeed; the loser retries on fresh data |
| `Source` on returns, refunds and tickets | Records who acted: `Customer`, `Agent`, `Staff` or `System` |
| Enums stored as text | Readable in the database, but members must never be renamed |
| All times in UTC | Values read back are marked as UTC |
| No cascading deletes in the database | Removing expired guests deletes child rows first, in one transaction |

## Life cycles

The diagrams show the states the running application can reach. Some enum values are used only by sample data, or never
set at all; the text below each diagram names them.

### Order

```mermaid
stateDiagram-v2
    [*] --> Placed : checkout
    Placed --> Processing : after 1 min
    Processing --> Shipped : after 3 min
    Shipped --> Delivered : after 10 min
    Placed --> Cancelled : customer or agent
    Processing --> Cancelled : customer or agent
    Delivered --> [*]
    Cancelled --> [*]
    note right of Shipped
        PartiallyShipped appears
        only in sample orders
    end note
```

The times count from checkout and are compressed for the demo. There is no background job: `FulfillmentSimulator`
catches orders up when that customer's orders are next read. Sample orders are not simulated, so they stay as
seeded. Cancelling refunds the full remaining amount immediately, whatever its size.

A simulated parcel goes from `InTransit` to `OutForDelivery` (after 6 minutes) to `Delivered`. `Delayed` appears only
in sample data, and nothing sets `Lost`. Whether a parcel can be *reported* lost is calculated: it is undelivered and
more than 5 days past its estimate.

### Return and refund

```mermaid
stateDiagram-v2
    state "Return" as R {
        [*] --> Approved : eligible items
        Approved --> Refunded : its refund is issued
    }
    state "Refund" as F {
        state check <<choice>>
        [*] --> check : requested
        check --> Issued : up to $50, or a cancellation
        check --> PendingApproval : over $50
    }
```

- Ineligible returns are refused rather than stored as `Rejected`.
- `Requested`, `Rejected`, `Received` and `Cancelled` returns, and `Rejected` refunds, are never set, because the app
  has no staff side. A `PendingApproval` refund therefore stays pending, and its return stays `Approved`.
- A pending refund still counts against what is left to refund, so the same money can't be requested twice.
- Tickets are always created `Open`, and nothing moves them on.

The policy numbers (30-day return window, $50 limit, 5 days for lost parcels, "Beauty & Health" as final sale) live in
[ShopPolicy.cs](../../ShoppingApp/Services/ShopPolicy.cs). Tests check that
[Policies/*.md](../../ShoppingApp/Policies) state the same values.

## Agent state

The agent has no database. The conversations it works with live in memory, so a restart ends them. They also expire
after two hours without activity. Copies of the text can outlive them; see
[Where conversation text is kept](#where-conversation-text-is-kept).

```mermaid
classDiagram
    direction LR
    class ConversationStore {
        in memory, up to 1000
        create(user_id)
        get(id, user_id)
    }
    class Conversation {
        id
        user_id
        turns
        last_route
        escalation
        escalation_key
        lock
    }
    class HistoryEntry {
        role
        text
        lookups
    }
    class PendingAction {
        id
        kind
        arguments
        summary
        idempotency_key
    }
    class TurnTrace {
        trace_id
        route
        outcome
        reply
        totals
    }
    class Span {
        kind
        name
        input
        output
        cost_usd
    }
    class BudgetLedger {
        day
        total
        users
    }
    ConversationStore o-- "*" Conversation
    Conversation *-- "*" HistoryEntry
    Conversation *-- "0..1" PendingAction
    Conversation ..> TurnTrace : one per turn
    TurnTrace *-- "*" Span
    TurnTrace ..> BudgetLedger : cost charged
```

| Entity | Defined in | Worth knowing |
|---|---|---|
| `Conversation` | [conversation.py](../../agent/src/support_agent/conversation.py) | Belongs to one user. The lock allows one turn at a time, and there is at most one support ticket |
| `PendingAction` | same | At most one, valid for the next turn only. Its idempotency key is fixed when the action is proposed |
| `HistoryEntry` | same | Text plus the *names* of earlier lookups, not their results; the model must look data up again |
| `TurnTrace`, `Span` | [tracing.py](../../agent/src/support_agent/tracing.py) | Everything a turn did. Logs, budgets and eval grading all read it |
| `BudgetLedger` | [limits.py](../../agent/src/support_agent/limits.py) | Today's spend. The only state that survives a restart, when a state file is configured |

### Where conversation text is kept

| Place | What | Production | Local |
|---|---|---|---|
| Agent memory | The whole conversation | Until a restart or 2 idle hours | Same |
| Browser `sessionStorage` | The last 100 messages | Until the tab closes | Same |
| `SupportTicket.Description` in the shop database | Up to 10 earlier messages plus the current one, cut at 4,000 characters | **Kept**, when a chat is escalated | Same |
| Trace files, `agent/traces/*.jsonl` | Every message, reply, lookup and result | Off (`SUPPORT_AGENT_TRACE_DIR=""` in the Dockerfile) | **On by default**, never cleaned up |
| Service log | One line per turn: ids, outcome, cost. No message text | 30 days in Log Analytics | Console |
| Eval results and recordings | Simulated conversations only | Not used | `agent/evals/` |

So a production conversation that isn't escalated leaves no transcript in this system. Messages also go to the Claude
API, where Anthropic's own retention terms apply.

The customer's token is deliberately missing from both tables: the agent uses it for one request and never stores it.
