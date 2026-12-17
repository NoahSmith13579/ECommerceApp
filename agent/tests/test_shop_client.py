"""ShopClient against a fake shop (httpx.MockTransport): retries, idempotency keys and the error contract."""

import json
import random
from decimal import Decimal

import httpx
import pytest

from support_agent.config import RetryPolicy
from support_agent.shop_client import (
    ShopApiError,
    ShopAuthError,
    ShopClient,
    ShopUnavailableError,
    new_idempotency_key,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


class FakeShop:
    """Answers requests from a script of responses and records what was sent."""

    def __init__(self, *responses: httpx.Response | Exception):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def error(
    status: int, code: str, message: str = "msg", details=None, headers=None
) -> httpx.Response:
    return httpx.Response(
        status,
        json={"error": code, "message": message, "details": details},
        headers=headers,
    )


def make_client(
    shop: FakeShop, sleeps: list[float], max_attempts: int = 4
) -> ShopClient:
    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    return ShopClient(
        "https://shop.test/",
        "token-123",
        retry=RetryPolicy(max_attempts=max_attempts, base_delay=0.5, max_delay=10.0),
        transport=httpx.MockTransport(shop),
        sleep=fake_sleep,
        rng=random.Random(42),
    )


async def test_sends_the_token_to_the_agent_api():
    shop = FakeShop(httpx.Response(200, json={"orders": []}))
    async with make_client(shop, []) as client:
        await client.list_orders(page=2, page_size=5)

    request = shop.requests[0]
    assert request.url == "https://shop.test/api/agent/orders?page=2&pageSize=5"
    assert request.headers["Authorization"] == "Bearer token-123"


async def test_retries_503_then_succeeds_with_backoff_and_retry_after():
    shop = FakeShop(
        error(503, "DatabaseWakingUp", headers={"Retry-After": "3"}),
        error(502, "BadGateway"),
        httpx.Response(200, json={"id": 7}),
    )
    sleeps: list[float] = []
    async with make_client(shop, sleeps) as client:
        order = await client.get_order(7)

    assert order == {"id": 7}
    assert len(shop.requests) == 3
    assert sleeps[0] >= 3  # Retry-After honoured
    assert 0 <= sleeps[1] <= 1.0  # second retry: full jitter up to base * 2


async def test_retry_after_is_capped_at_max_delay():
    shop = FakeShop(
        error(429, "TooManyRequests", headers={"Retry-After": "60"}),
        httpx.Response(200, json=[]),
    )
    sleeps: list[float] = []
    async with make_client(shop, sleeps) as client:
        await client.list_tickets()

    assert sleeps == [10.0]


async def test_network_errors_are_retried_and_then_reported():
    shop = FakeShop(*(httpx.ConnectError("refused") for _ in range(3)))
    sleeps: list[float] = []
    async with make_client(shop, sleeps, max_attempts=3) as client:
        with pytest.raises(ShopUnavailableError) as raised:
            await client.list_policies()

    assert raised.value.attempts == 3
    assert "ConnectError" in raised.value.last
    assert len(sleeps) == 2  # no sleep after the last attempt


async def test_a_retried_action_sends_the_same_idempotency_key_every_time():
    shop = FakeShop(
        httpx.ReadTimeout("timed out"),  # the first attempt may have reached the shop
        error(500, "Error"),
        httpx.Response(200, json={"refund": {"id": 1}, "replayed": True}),
    )
    key = new_idempotency_key()
    async with make_client(shop, []) as client:
        result = await client.request_refund(
            12, Decimal("16.49"), "Late delivery", idempotency_key=key
        )

    assert result["replayed"] is True
    assert [r.headers["Idempotency-Key"] for r in shop.requests] == [key, key, key]
    assert json.loads(shop.requests[0].content) == {
        "amount": 16.49,
        "reason": "Late delivery",
        "returnId": None,
    }


async def test_business_rule_errors_are_raised_without_retrying():
    shop = FakeShop(
        error(
            422,
            "ExceedsRefundable",
            "At most 10.00 can still be refunded",
            {"refundable": 10.0},
        )
    )
    sleeps: list[float] = []
    async with make_client(shop, sleeps) as client:
        with pytest.raises(ShopApiError) as raised:
            await client.request_refund(12, 50, "Goodwill", idempotency_key="k1")

    assert (raised.value.status, raised.value.error) == (422, "ExceedsRefundable")
    assert raised.value.details == {"refundable": 10.0}
    assert len(shop.requests) == 1 and sleeps == []


async def test_not_found_and_key_reuse_are_api_errors():
    shop = FakeShop(error(404, "OrderNotFound"), error(409, "IdempotencyKeyReused"))
    async with make_client(shop, []) as client:
        with pytest.raises(ShopApiError, match="OrderNotFound"):
            await client.get_order(999)
        with pytest.raises(ShopApiError, match="IdempotencyKeyReused"):
            await client.create_ticket("Subject", "Description", idempotency_key="k1")


async def test_expired_token_raises_auth_error_without_retrying():
    shop = FakeShop(httpx.Response(401))  # JWT bearer answers 401 with an empty body
    async with make_client(shop, []) as client:
        with pytest.raises(ShopAuthError) as raised:
            await client.list_orders()

    assert raised.value.error == "Unauthorized"
    assert len(shop.requests) == 1


async def test_create_return_sends_items_in_the_api_shape():
    shop = FakeShop(httpx.Response(201, json={"return": {"id": 3}, "replayed": False}))
    async with make_client(shop, []) as client:
        await client.create_return(
            5, [(11, 1), (12, 2)], "Damaged", idempotency_key="r1", comment="Cracked"
        )

    request = shop.requests[0]
    assert request.url.path == "/api/agent/orders/5/returns"
    assert json.loads(request.content) == {
        "items": [
            {"orderItemId": 11, "quantity": 1},
            {"orderItemId": 12, "quantity": 2},
        ],
        "reason": "Damaged",
        "comment": "Cracked",
    }


@pytest.mark.parametrize("key", ["", "   ", "k" * 65])
async def test_invalid_idempotency_keys_are_refused_before_sending(key):
    shop = FakeShop()
    async with make_client(shop, []) as client:
        with pytest.raises(ValueError):
            await client.create_ticket("s", "d", idempotency_key=key)
    assert shop.requests == []
