"""An in-memory stand-in for the shop's /api/agent API, enough to drive the agent end to end in tests.

Shapes follow ShoppingApp/Api/AgentDtos.cs (camelCase JSON, enums as names). It enforces the shop's own
rules (cancel before shipping, refund at most what is refundable, idempotent creates) but not the policy
the guard adds, so tests can see what the guard catches.
"""

from __future__ import annotations

import base64
import copy
import json
import re
from decimal import Decimal
from typing import Any

import httpx

from support_agent.shop_client import ShopClient

USER_ID = "user-1"
BASE_URL = "https://shop.test"


def make_token(sub: str = USER_ID) -> str:
    def part(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return f"{part({'alg': 'HS256'})}.{part({'sub': sub, 'scope': 'agent'})}.signature"


TOKEN = make_token()


def _item(
    item_id: int, name: str, price: float, qty: int = 1, category: str = "Home"
) -> dict[str, Any]:
    return {
        "orderItemId": item_id,
        "productId": item_id * 10,
        "productName": name,
        "category": category,
        "quantity": qty,
        "unitPrice": price,
    }


def _shipment(
    shipment_id: int,
    status: str,
    items: list[tuple[int, int]],
    *,
    eta: str,
    lost: bool = False,
) -> dict[str, Any]:
    return {
        "id": shipment_id,
        "carrier": "ShipFast",
        "trackingNumber": f"SF{shipment_id:06d}",
        "status": status,
        "shippedAt": "2026-12-01T10:00:00Z",
        "estimatedDelivery": eta,
        "deliveredAt": "2026-12-05T10:00:00Z" if status == "Delivered" else None,
        "canReportLost": lost,
        "items": [{"orderItemId": i, "quantity": q} for i, q in items],
        "events": [],
    }


def _order(
    order_id: int,
    status: str,
    items: list[dict[str, Any]],
    shipments: list[dict[str, Any]] | None = None,
    returns: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "id": order_id,
        "placedAt": "2026-11-30T09:00:00Z",
        "status": status,
        "total": float(
            sum(Decimal(str(i["unitPrice"])) * i["quantity"] for i in items)
        ),
        "shippingAddress": None,
        "items": items,
        "statusHistory": [],
        "shipments": shipments or [],
        "returns": returns or [],
        "refunds": [],
    }


def _return(
    return_id: int,
    order_id: int,
    status: str,
    reason: str,
    items: list[tuple[int, int]],
) -> dict[str, Any]:
    return {
        "id": return_id,
        "orderId": order_id,
        "status": status,
        "reason": reason,
        "comment": None,
        "source": "Customer",
        "createdAt": "2026-12-10T10:00:00Z",
        "resolvedAt": None,
        "items": [{"orderItemId": i, "quantity": q} for i, q in items],
    }


def world() -> dict[int, dict[str, Any]]:
    """The seeded orders, one per support situation."""
    return {
        # Not shipped: cancellable.
        1: _order(1, "Processing", [_item(11, "Desk Lamp", 34.99)]),
        # On its way, not late.
        2: _order(
            2,
            "Shipped",
            [_item(21, "Headphones", 59.99)],
            [_shipment(201, "InTransit", [(21, 1)], eta="2026-12-20T00:00:00Z")],
        ),
        # Well past its estimate: can be reported lost.
        3: _order(
            3,
            "Shipped",
            [_item(31, "Camera", 249.00), _item(32, "Strap", 15.00)],
            [
                _shipment(
                    301,
                    "Delayed",
                    [(31, 1), (32, 1)],
                    eta="2026-12-05T00:00:00Z",
                    lost=True,
                )
            ],
        ),
        # Delivered recently: a returnable mug, a final-sale face cream.
        4: _order(
            4,
            "Delivered",
            [
                _item(41, "Mug", 12.50, qty=2),
                _item(42, "Face Cream", 20.00, category="Beauty & Health"),
            ],
            [
                _shipment(
                    401, "Delivered", [(41, 2), (42, 1)], eta="2026-12-06T00:00:00Z"
                )
            ],
        ),
        # Approved returns: one not received (no longer needed), one damaged.
        5: _order(
            5,
            "Delivered",
            [_item(51, "Book", 18.00), _item(52, "Vase", 40.00)],
            [
                _shipment(
                    501, "Delivered", [(51, 1), (52, 1)], eta="2026-12-06T00:00:00Z"
                )
            ],
            [
                _return(501, 5, "Approved", "NoLongerNeeded", [(51, 1)]),
                _return(502, 5, "Approved", "Damaged", [(52, 1)]),
            ],
        ),
        # Delivered long ago: outside the return window.
        6: _order(
            6,
            "Delivered",
            [_item(61, "Kettle", 45.00)],
            [_shipment(601, "Delivered", [(61, 1)], eta="2026-09-01T00:00:00Z")],
        ),
    }


POLICIES = {
    "returns": (
        "Returns",
        "# Returns\n\nYou can return most items within **30 days of delivery**.",
    ),
    "refunds": (
        "Refunds",
        "# Refunds\n\nRefunds of **$50 or less** are issued immediately.",
    ),
    "shipping": (
        "Shipping & delivery",
        "# Shipping\n\nStandard delivery takes 3-7 business days.",
    ),
    "cancellations": (
        "Cancellations",
        "# Cancellations\n\nYou can cancel an order until it ships.",
    ),
}

FINAL_SALE = {"Beauty & Health"}
WINDOW_EXPIRED_ORDERS = {6}


def refundable(order: dict[str, Any]) -> Decimal:
    refunded = sum(
        (
            Decimal(str(r["amount"]))
            for r in order["refunds"]
            if r["status"] != "Rejected"
        ),
        Decimal(0),
    )
    return max(Decimal(0), Decimal(str(order["total"])) - refunded)


def detail(order: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(order)
    out["refundable"] = float(refundable(order))
    out["canCancel"] = order["status"] in ("Placed", "Processing")
    return out


def eligibility(order: dict[str, Any]) -> dict[str, Any]:
    delivered: dict[int, int] = {}
    for s in order["shipments"]:
        if s["status"] == "Delivered":
            for i in s["items"]:
                delivered[i["orderItemId"]] = (
                    delivered.get(i["orderItemId"], 0) + i["quantity"]
                )
    returned: dict[int, int] = {}
    for r in order["returns"]:
        if r["status"] not in ("Rejected", "Cancelled"):
            for i in r["items"]:
                returned[i["orderItemId"]] = (
                    returned.get(i["orderItemId"], 0) + i["quantity"]
                )
    lines = []
    for item in order["items"]:
        item_id = item["orderItemId"]
        got, back = delivered.get(item_id, 0), returned.get(item_id, 0)
        if got == 0:
            status = "NotDelivered"
        elif order["id"] in WINDOW_EXPIRED_ORDERS:
            status = "WindowExpired"
        elif back >= got:
            status = "FullyReturned"
        elif item["category"] in FINAL_SALE:
            status = "FinalSale"
        else:
            status = "Eligible"
        lines.append(
            {
                "orderItemId": item_id,
                "productName": item["productName"],
                "category": item["category"],
                "unitPrice": item["unitPrice"],
                "orderedQuantity": item["quantity"],
                "deliveredQuantity": got,
                "alreadyReturnedQuantity": back,
                "returnableQuantity": max(0, got - back)
                if status in ("Eligible", "FinalSale")
                else 0,
                "deliveredAt": "2026-12-05T10:00:00Z" if got else None,
                "returnBy": "2026-09-30T10:00:00Z"
                if order["id"] in WINDOW_EXPIRED_ORDERS
                else "2027-01-04T10:00:00Z",
                "status": status,
            }
        )
    return {
        "orderId": order["id"],
        "orderStatus": order["status"],
        "returnWindowDays": 30,
        "lines": lines,
    }


class FakeShop:
    def __init__(self, token: str = TOKEN):
        self.token = token
        self.orders = world()
        self.tickets: list[dict[str, Any]] = []
        self.requests: list[httpx.Request] = []
        self._keys: dict[str, tuple[str, Any]] = {}
        self._ids = {"refund": 900, "return": 700, "ticket": 100}
        self.down = False  # answer 503 to everything

    # ---- what tests look at ----

    def posts(self, path_part: str = "") -> list[httpx.Request]:
        return [
            r for r in self.requests if r.method == "POST" and path_part in r.url.path
        ]

    def client(self, token: str | None = None) -> ShopClient:
        async def no_sleep(_: float) -> None:
            pass

        return ShopClient(
            BASE_URL,
            token or self.token,
            transport=httpx.MockTransport(self),
            sleep=no_sleep,
        )

    # ---- the API ----

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            return _error(503, "DatabaseWakingUp", "Waking up")
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return httpx.Response(401)
        path = request.url.path.removeprefix("/api/agent/")
        body = json.loads(request.content) if request.content else {}
        key = request.headers.get("Idempotency-Key")

        if request.method == "GET":
            return self._get(path, request)
        if key is not None and key in self._keys:
            fingerprint, response = self._keys[key]
            if fingerprint != f"{path}:{request.content!r}":
                return _error(409, "IdempotencyKeyReused", "Key reused")
            replay = copy.deepcopy(response)
            replay["replayed"] = True
            return httpx.Response(200, json=replay)
        response = self._post(path, body, key)
        if key is not None and response.status_code == 201:
            self._keys[key] = (f"{path}:{request.content!r}", response.json())
        return response

    def _get(self, path: str, request: httpx.Request) -> httpx.Response:
        if path == "orders":
            orders = sorted(self.orders.values(), key=lambda o: -o["id"])
            return httpx.Response(
                200,
                json={
                    "page": 1,
                    "pageSize": 10,
                    "totalCount": len(orders),
                    "totalPages": 1,
                    "orders": [
                        {
                            "id": o["id"],
                            "placedAt": o["placedAt"],
                            "status": o["status"],
                            "total": o["total"],
                            "items": [
                                {
                                    "orderItemId": i["orderItemId"],
                                    "productName": i["productName"],
                                    "quantity": i["quantity"],
                                }
                                for i in o["items"]
                            ],
                        }
                        for o in orders
                    ],
                },
            )
        if m := re.fullmatch(r"orders/(\d+)(/return-eligibility)?", path):
            order = self.orders.get(int(m[1]))
            if order is None:
                return _error(
                    404,
                    "OrderNotFound",
                    "No order with that number was found on this account.",
                )
            return httpx.Response(
                200, json=eligibility(order) if m[2] else detail(order)
            )
        if path == "policies":
            return httpx.Response(
                200, json=[{"slug": s, "title": t} for s, (t, _) in POLICIES.items()]
            )
        if m := re.fullmatch(r"policies/([\w-]+)", path):
            if m[1] not in POLICIES:
                return _error(
                    404, "PolicyNotFound", "No policy document with that name."
                )
            title, markdown = POLICIES[m[1]]
            return httpx.Response(
                200, json={"slug": m[1], "title": title, "markdown": markdown}
            )
        if path == "tickets":
            return httpx.Response(200, json=list(reversed(self.tickets)))
        return httpx.Response(404)

    def _post(self, path: str, body: dict[str, Any], key: str | None) -> httpx.Response:
        if path == "tickets":
            if key is None:
                return _error(400, "IdempotencyKeyRequired", "Send a key")
            if body.get("orderId") is not None and body["orderId"] not in self.orders:
                return _error(
                    422,
                    "OrderNotFound",
                    "No order with that number was found on this account.",
                )
            self._ids["ticket"] += 1
            ticket = {
                "id": self._ids["ticket"],
                "orderId": body.get("orderId"),
                "subject": body["subject"],
                "description": body["description"],
                "status": "Open",
                "priority": body.get("priority", "Normal"),
                "source": "Agent",
                "createdAt": "2026-12-18T10:00:00Z",
                "updatedAt": "2026-12-18T10:00:00Z",
            }
            self.tickets.append(ticket)
            return httpx.Response(201, json={"ticket": ticket, "replayed": False})

        m = re.fullmatch(r"orders/(\d+)/(cancel|returns|refunds)", path)
        if m is None:
            return httpx.Response(404)
        order = self.orders.get(int(m[1]))
        if order is None:
            return _error(
                404,
                "OrderNotFound",
                "No order with that number was found on this account.",
            )
        action = m[2]
        if action == "cancel":
            if order["status"] == "Cancelled":
                return httpx.Response(
                    200,
                    json={
                        "status": "Cancelled",
                        "alreadyCancelled": True,
                        "refund": order["refunds"][0] if order["refunds"] else None,
                    },
                )
            if order["status"] not in ("Placed", "Processing"):
                return _error(
                    422,
                    "NotCancellable",
                    f"The order is {order['status']} and can no longer be cancelled.",
                    {"status": order["status"]},
                )
            refund = self._add_refund(order, refundable(order), "Order cancelled", None)
            order["status"] = "Cancelled"
            return httpx.Response(
                200,
                json={
                    "status": "Cancelled",
                    "alreadyCancelled": False,
                    "refund": refund,
                },
            )
        if key is None:
            return _error(400, "IdempotencyKeyRequired", "Send a key")
        if action == "returns":
            self._ids["return"] += 1
            ret = _return(
                self._ids["return"],
                order["id"],
                "Approved",
                body["reason"],
                [(i["orderItemId"], i["quantity"]) for i in body["items"]],
            )
            order["returns"].append(ret)
            return httpx.Response(201, json={"return": ret, "replayed": False})
        amount = Decimal(str(body["amount"]))
        before = refundable(order)
        if amount > before:
            return _error(
                422,
                "ExceedsRefundable",
                f"At most {before:.2f} can still be refunded on this order.",
                {"refundable": float(before)},
            )
        refund = self._add_refund(order, amount, body["reason"], body.get("returnId"))
        return httpx.Response(
            201,
            json={
                "refund": refund,
                "refundableBefore": float(before),
                "replayed": False,
            },
        )

    def _add_refund(
        self, order: dict[str, Any], amount: Decimal, reason: str, return_id: int | None
    ) -> dict[str, Any]:
        self._ids["refund"] += 1
        refund = {
            "id": self._ids["refund"],
            "orderId": order["id"],
            "returnId": return_id,
            "amount": float(amount),
            "status": "Issued" if amount <= 50 else "PendingApproval",
            "reason": reason,
            "source": "Agent",
            "createdAt": "2026-12-18T10:00:00Z",
        }
        order["refunds"].append(refund)
        return refund


def _error(status: int, code: str, message: str, details: Any = None) -> httpx.Response:
    return httpx.Response(
        status, json={"error": code, "message": message, "details": details}
    )
