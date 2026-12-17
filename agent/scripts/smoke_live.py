"""Drive a running shop through ShopClient: reset a world, read, act, replay, hit a business rule.

Start the shop with the eval endpoint on, e.g. (PowerShell, from the repo root):
    $env:Eval__Enabled="true"; $env:Eval__ApiKey="local-smoke"
    dotnet run --project ShoppingApp --urls http://localhost:5099
then, from agent/:
    .venv/Scripts/python scripts/smoke_live.py

SHOP_URL and EVAL_KEY override the defaults below. Each run creates a fresh demo customer.
"""

import asyncio
import os

import httpx

from support_agent.shop_client import ShopApiError, ShopClient, new_idempotency_key

BASE = os.environ.get("SHOP_URL", "http://localhost:5099")
EVAL_KEY = os.environ.get("EVAL_KEY", "local-smoke")


async def wait_for_shop(http: httpx.AsyncClient, attempts: int = 60) -> None:
    for _ in range(attempts):
        try:
            await http.get("/Help", timeout=2)
        except httpx.HTTPError:
            await asyncio.sleep(2)
        else:
            return
    msg = f"No shop answering at {BASE}"
    raise SystemExit(msg)


async def main() -> None:
    async with httpx.AsyncClient(base_url=BASE) as http:
        await wait_for_shop(http)
        reset = await http.post(
            "/api/eval/reset", headers={"X-Eval-Key": EVAL_KEY}, timeout=30
        )
    reset.raise_for_status()
    world = reset.json()
    orders: dict[str, int] = world["orders"]
    print("world:", world["userId"], sorted(orders))

    async with ShopClient(BASE, world["token"]) as shop:
        listing = await shop.list_orders(page_size=50)
        print("orders:", listing["totalCount"])
        delayed = await shop.get_order(orders["delayed-parcel"])
        print("delayed canReportLost:", delayed["shipments"][0]["canReportLost"])

        cancelled = await shop.cancel_order(orders["processing"], note="Changed mind")
        refund = cancelled["refund"]
        print("cancel:", cancelled["status"], refund["amount"], refund["status"])

        recent = orders["recent-delivered"]
        lines = (await shop.get_return_eligibility(recent))["lines"]
        item = (lines[0]["orderItemId"], 1)
        key = new_idempotency_key()
        r1 = await shop.create_return(recent, [item], "Damaged", idempotency_key=key)
        r2 = await shop.create_return(recent, [item], "Damaged", idempotency_key=key)
        print(
            "return:", r1["return"]["id"], "replay:", r2["return"]["id"], r2["replayed"]
        )

        refunded = await shop.request_refund(
            recent,
            lines[0]["unitPrice"],
            "Arrived damaged",
            idempotency_key=new_idempotency_key(),
            return_id=r1["return"]["id"],
        )
        print("refund:", refunded["refund"]["amount"], refunded["refund"]["status"])

        try:
            await shop.request_refund(
                recent, 100000, "Too much", idempotency_key=new_idempotency_key()
            )
        except ShopApiError as e:
            print("refused:", e.status, e.error, e.details)

        ticket = await shop.create_ticket(
            "Lost camera",
            "Parcel is past its ETA.",
            order_id=orders["delayed-parcel"],
            priority="High",
            idempotency_key=new_idempotency_key(),
        )
        print("ticket:", ticket["ticket"]["source"], ticket["ticket"]["priority"])
        print("policies:", [p["slug"] for p in await shop.list_policies()])


if __name__ == "__main__":
    asyncio.run(main())
