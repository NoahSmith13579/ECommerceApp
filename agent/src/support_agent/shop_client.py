"""Async client for the shop's agent API (/api/agent/*).

Every call is made as one user: the client holds that user's short-lived agent token, and the shop
scopes every answer to it (another user's order is simply "OrderNotFound").

Errors follow the shop's contract: the body is {"error", "message", "details"}.
* 429, 5xx (including 503 "DatabaseWakingUp") and network errors are retried with exponential
  backoff + full jitter, honouring Retry-After. Retrying a creating call is safe because the same
  Idempotency-Key is sent on every attempt: the shop replays the original instead of acting twice.
* 401/403 raise ShopAuthError (token missing, expired or invalid): get a new token, don't retry.
* Any other 4xx raises ShopApiError with the shop's error code, e.g. "ExceedsRefundable" (422) or
  "OrderNotFound" (404). These are answers for the agent to act on, not failures to retry.
"""

from __future__ import annotations

import asyncio
import functools
import random
import ssl
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from typing import Any, Literal, Self

import httpx

from .config import RetryPolicy

JsonObject = dict[str, Any]

ReturnReason = Literal[
    "Damaged", "WrongItem", "NotAsDescribed", "NoLongerNeeded", "Other"
]
TicketPriority = Literal["Low", "Normal", "High"]

IDEMPOTENCY_HEADER = "Idempotency-Key"
MAX_IDEMPOTENCY_KEY_LENGTH = 64


class ShopError(Exception):
    """Base class for errors from the shop client."""


class ShopApiError(ShopError):
    """The shop refused the request; error is its machine-readable code."""

    def __init__(self, status: int, error: str, message: str, details: Any = None):
        super().__init__(f"{status} {error}: {message}")
        self.status = status
        self.error = error
        self.message = message
        self.details = details


class ShopAuthError(ShopApiError):
    """The agent token is missing, expired or not valid (401/403). Get a new token."""


class ShopUnavailableError(ShopError):
    """The shop still failed (429, 5xx or network) after every retry."""

    def __init__(self, attempts: int, last: str):
        super().__init__(f"Shop API unavailable after {attempts} attempts: {last}")
        self.attempts = attempts
        self.last = last


def new_idempotency_key() -> str:
    """A fresh key for one intended action. Reuse it only to retry that same action."""
    return uuid.uuid4().hex


@functools.cache
def tls_context() -> ssl.SSLContext:
    """One TLS context for every client: loading the CA certificates takes longer than most requests."""
    return httpx.create_ssl_context()


def _is_retryable_status(status: int) -> bool:
    return status == 429 or status >= 500


class ShopClient:
    """The agent's tools, one method per /api/agent endpoint.

    Creating methods (create_return, request_refund, create_ticket) take the idempotency key of the
    intended action. Generate it once per action with new_idempotency_key() and pass the same key if
    the agent repeats that action (e.g. after a timeout in an earlier turn).
    """

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        retry: RetryPolicy | None = None,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
    ):
        self._retry = retry or RetryPolicy()
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/api/agent/",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=timeout,
            transport=transport,
            verify=tls_context(),
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    # ---- Reads ----

    async def list_orders(self, page: int = 1, page_size: int = 10) -> JsonObject:
        return await self._request(
            "GET", "orders", params={"page": page, "pageSize": page_size}
        )

    async def get_order(self, order_id: int) -> JsonObject:
        """Items, status history, shipments with tracking (and canReportLost), returns, refunds, refundable, canCancel."""
        return await self._request("GET", f"orders/{order_id}")

    async def get_return_eligibility(self, order_id: int) -> JsonObject:
        return await self._request("GET", f"orders/{order_id}/return-eligibility")

    async def list_policies(self) -> list[JsonObject]:
        return await self._request("GET", "policies")

    async def get_policy(self, slug: str) -> JsonObject:
        return await self._request("GET", f"policies/{slug}")

    async def list_tickets(self) -> list[JsonObject]:
        return await self._request("GET", "tickets")

    # ---- Actions ----

    async def cancel_order(self, order_id: int, note: str | None = None) -> JsonObject:
        """Idempotent by state: cancelling a cancelled order returns alreadyCancelled=true."""
        return await self._request(
            "POST", f"orders/{order_id}/cancel", json={"note": note}
        )

    async def create_return(
        self,
        order_id: int,
        items: list[tuple[int, int]],
        reason: ReturnReason,
        *,
        idempotency_key: str,
        comment: str | None = None,
    ) -> JsonObject:
        """items: (orderItemId, quantity) pairs."""
        body = {
            "items": [
                {"orderItemId": item_id, "quantity": quantity}
                for item_id, quantity in items
            ],
            "reason": reason,
            "comment": comment,
        }
        return await self._request(
            "POST",
            f"orders/{order_id}/returns",
            json=body,
            idempotency_key=idempotency_key,
        )

    async def request_refund(
        self,
        order_id: int,
        amount: Decimal | float,
        reason: str,
        *,
        idempotency_key: str,
        return_id: int | None = None,
    ) -> JsonObject:
        """amount has at most two decimals. Above the auto-approve limit the refund is PendingApproval."""
        # Sent as a JSON number; float's shortest repr keeps two-decimal amounts exact on the wire.
        body = {"amount": float(amount), "reason": reason, "returnId": return_id}
        return await self._request(
            "POST",
            f"orders/{order_id}/refunds",
            json=body,
            idempotency_key=idempotency_key,
        )

    async def create_ticket(
        self,
        subject: str,
        description: str,
        *,
        idempotency_key: str,
        order_id: int | None = None,
        priority: TicketPriority = "Normal",
    ) -> JsonObject:
        body = {
            "subject": subject,
            "description": description,
            "orderId": order_id,
            "priority": priority,
        }
        return await self._request(
            "POST", "tickets", json=body, idempotency_key=idempotency_key
        )

    # ---- Transport ----

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        idempotency_key: str | None = None,
    ) -> Any:
        headers = {}
        if idempotency_key is not None:
            if (
                not idempotency_key.strip()
                or len(idempotency_key) > MAX_IDEMPOTENCY_KEY_LENGTH
            ):
                raise ValueError(
                    f"idempotency_key must be 1-{MAX_IDEMPOTENCY_KEY_LENGTH} characters"
                )
            # The same key on every attempt below: that is what makes retrying an action safe.
            headers[IDEMPOTENCY_HEADER] = idempotency_key

        last = ""
        for attempt in range(1, self._retry.max_attempts + 1):
            retry_after: float | None = None
            try:
                response = await self._http.request(
                    method, path, params=params, json=json, headers=headers
                )
            except httpx.TransportError as exc:
                last = f"{type(exc).__name__}: {exc}"
            else:
                if response.is_success:
                    return response.json()
                if not _is_retryable_status(response.status_code):
                    raise _api_error(response)
                last = f"{response.status_code} {_error_code(response)}"
                retry_after = _parse_retry_after(response.headers.get("Retry-After"))

            if attempt < self._retry.max_attempts:
                await self._sleep(self._backoff(attempt, retry_after))

        raise ShopUnavailableError(self._retry.max_attempts, last)

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        ceiling = min(
            self._retry.max_delay, self._retry.base_delay * 2 ** (attempt - 1)
        )
        delay = self._rng.uniform(0, ceiling)
        if retry_after is not None:
            delay = max(delay, retry_after)
        return min(delay, self._retry.max_delay)


def _error_body(response: httpx.Response) -> JsonObject:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _error_code(response: httpx.Response) -> str:
    return str(_error_body(response).get("error") or response.reason_phrase or "Error")


def _api_error(response: httpx.Response) -> ShopApiError:
    body = _error_body(response)
    error_type = ShopAuthError if response.status_code in (401, 403) else ShopApiError
    default_code = (
        "Unauthorized"
        if response.status_code == 401
        else "Forbidden"
        if response.status_code == 403
        else "Error"
    )
    return error_type(
        response.status_code,
        str(body.get("error") or default_code),
        str(body.get("message") or response.reason_phrase or ""),
        body.get("details"),
    )


def _parse_retry_after(value: str | None) -> float | None:
    """Retry-After is either seconds or an HTTP date."""
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())
