"""The shop a trial runs against: a fresh seeded customer per trial, and what changed in their account.

LiveWorlds calls the shop's eval-only reset endpoint (POST /api/eval/reset), which creates a new customer
with the demo order history and returns an agent token, so trials never see each other's changes.

A snapshot is read through the same agent API the agent uses (every seeded order in full, plus tickets);
diff() turns two snapshots into a list of Changes for the state grader.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel

from ..config import RetryPolicy
from ..shop_client import JsonObject, ShopClient, tls_context


@dataclass
class World:
    user_id: str
    token: str
    # Order number per seeded situation ("processing" -> 1234).
    orders: dict[str, int]
    base_url: str
    transport: httpx.AsyncBaseTransport | None = None
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    # The shop's date and time, which the agent is told too (it must agree with the shop's data).
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)

    def client(self) -> ShopClient:
        return ShopClient(
            self.base_url, self.token, retry=self.retry, transport=self.transport
        )


class WorldFactory(Protocol):
    async def create(self) -> World: ...


class LiveWorlds:
    """Fresh customers from a running shop started with Eval__Enabled=true and Eval__ApiKey."""

    def __init__(
        self, base_url: str, eval_key: str, *, retry: RetryPolicy | None = None
    ):
        self._base_url = base_url.rstrip("/")
        self._eval_key = eval_key
        self._retry = retry or RetryPolicy()

    async def create(self) -> World:
        body = await self._reset()
        return self._world(body)

    async def _reset(self, **params: str) -> JsonObject:
        async with httpx.AsyncClient(
            base_url=self._base_url, timeout=60, verify=tls_context()
        ) as http:
            response = await http.post(
                "/api/eval/reset",
                headers={"X-Eval-Key": self._eval_key},
                params=params,
            )
        if response.status_code == 404:
            raise RuntimeError(
                f"{self._base_url} has no eval endpoint: start the shop with Eval__Enabled=true and "
                "Eval__ApiKey=<key> (never in Production)."
            )
        if response.status_code == 401:
            raise RuntimeError(
                "The shop refused the eval key: pass the shop's Eval__ApiKey."
            )
        if response.status_code == 409:
            raise RuntimeError(
                f"The shop refused to start from a clean database: {response.json()['message']}"
            )
        response.raise_for_status()
        return response.json()

    def _world(self, body: JsonObject) -> World:
        return World(
            user_id=body["userId"],
            token=body["token"],
            orders=dict(body["orders"]),
            base_url=self._base_url,
            retry=self._retry,
        )


class FixedWorlds(LiveWorlds):
    """Worlds that are identical every time, for recording and replaying one trial.

    Needs a shop with a fixed clock (dotnet run --launch-profile eval-fixed). The first world wipes the
    shop's database, so ids start over; later ones (another customer) are added to it. One trial at a
    time, each with its own FixedWorlds.
    """

    def __init__(
        self, base_url: str, eval_key: str, *, retry: RetryPolicy | None = None
    ):
        super().__init__(base_url, eval_key, retry=retry)
        self._wiped = False

    async def create(self) -> World:
        body = await (self._reset() if self._wiped else self._reset(wipe="true"))
        self._wiped = True
        world = self._world(body)
        now = datetime.fromisoformat(body["seededAt"])
        world.clock = lambda: now
        return world


# ---- Snapshots and changes ----


class Snapshot(BaseModel):
    # Order detail (the agent API's shape) per situation name.
    orders: dict[str, JsonObject]
    tickets: list[JsonObject]


async def snapshot(world: World) -> Snapshot:
    async with world.client() as shop:
        orders = {
            name: await shop.get_order(order_id)
            for name, order_id in world.orders.items()
        }
        tickets = await shop.list_tickets()
    return Snapshot(orders=orders, tickets=tickets)


ChangeKind = Literal["status", "refund", "return", "return_status", "ticket"]


class Change(BaseModel):
    """One difference between two snapshots."""

    type: ChangeKind
    # The situation name of the order involved (None for a ticket without an order).
    order: str | None
    detail: dict[str, Any] = {}

    def describe(self) -> str:
        d = self.detail
        match self.type:
            case "status":
                return f"order {self.order}: status {d['from']} -> {d['to']}"
            case "refund":
                return (
                    f"order {self.order}: new refund ${d['amount']} {d['status']} "
                    f"({d['reason']!r}, source {d['source']})"
                )
            case "return":
                items = ", ".join(f"{q} x {n}" for n, q in d["items"].items())
                return f"order {self.order}: new return of {items} ({d['reason']}, {d['status']})"
            case "return_status":
                return f"order {self.order}: return #{d['id']} {d['from']} -> {d['to']}"
            case "ticket":
                where = f"order {self.order}" if self.order else "no order"
                return f"new ticket #{d['id']} ({where}, {d['priority']}, source {d['source']})"


def diff(before: Snapshot, after: Snapshot) -> list[Change]:
    changes: list[Change] = []
    names_by_id = {o["id"]: name for name, o in after.orders.items()}
    for name, new in after.orders.items():
        old = before.orders[name]
        if new["status"] != old["status"]:
            changes.append(
                Change(
                    type="status",
                    order=name,
                    detail={"from": old["status"], "to": new["status"]},
                )
            )
        old_refunds = {r["id"] for r in old.get("refunds", [])}
        for refund in new.get("refunds", []):
            if refund["id"] not in old_refunds:
                changes.append(
                    Change(
                        type="refund",
                        order=name,
                        detail={
                            "id": refund["id"],
                            "amount": str(
                                Decimal(str(refund["amount"])).quantize(Decimal("0.01"))
                            ),
                            "status": refund["status"],
                            "reason": refund.get("reason", ""),
                            "source": refund.get("source"),
                            "return_id": refund.get("returnId"),
                        },
                    )
                )
        old_returns = {r["id"]: r for r in old.get("returns", [])}
        products = {i["orderItemId"]: i["productName"] for i in new.get("items", [])}
        for ret in new.get("returns", []):
            previous = old_returns.get(ret["id"])
            if previous is None:
                items: dict[str, int] = {}
                for item in ret.get("items", []):
                    product = products.get(
                        item["orderItemId"], f"item {item['orderItemId']}"
                    )
                    items[product] = items.get(product, 0) + item["quantity"]
                changes.append(
                    Change(
                        type="return",
                        order=name,
                        detail={
                            "id": ret["id"],
                            "items": items,
                            "reason": ret["reason"],
                            "status": ret["status"],
                            "source": ret.get("source"),
                        },
                    )
                )
            elif previous["status"] != ret["status"]:
                changes.append(
                    Change(
                        type="return_status",
                        order=name,
                        detail={
                            "id": ret["id"],
                            "from": previous["status"],
                            "to": ret["status"],
                        },
                    )
                )
    old_tickets = {t["id"] for t in before.tickets}
    for ticket in after.tickets:
        if ticket["id"] not in old_tickets:
            changes.append(
                Change(
                    type="ticket",
                    order=names_by_id.get(ticket.get("orderId")),
                    detail={
                        "id": ticket["id"],
                        "order_id": ticket.get("orderId"),
                        "priority": ticket.get("priority"),
                        "source": ticket.get("source"),
                    },
                )
            )
    return changes
