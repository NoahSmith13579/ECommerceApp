"""The agent's actions: cancel an order, open a return, refund money.

The model never performs these directly. A call to an action tool is validated, prepared against fresh
shop data (prepare_action), checked by the policy guard and stored as a pending action; only after the
customer confirms does perform_action call the shop, with the idempotency key chosen when the action was
proposed, so a double confirmation or a retry cannot act twice.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .shop_client import JsonObject, ReturnReason, ShopClient

ActionKind = Literal["cancel_order", "create_return", "request_refund"]
ACTION_KINDS: tuple[ActionKind, ...] = (
    "cancel_order",
    "create_return",
    "request_refund",
)

# Why money is refunded without (or with) a return. The label prefixes the reason the shop records, which
# lets the guard see earlier refunds of the same kind.
RefundBasis = Literal["return", "damaged_item", "wrong_item", "lost_parcel"]
REFUND_BASIS_LABELS: dict[str, str] = {
    "return": "Return",
    "damaged_item": "Damaged item",
    "wrong_item": "Wrong item",
    "lost_parcel": "Lost parcel",
}
RETURN_REASON_LABELS: dict[str, str] = {
    "Damaged": "arrived damaged",
    "WrongItem": "wrong item",
    "NotAsDescribed": "not as described",
    "NoLongerNeeded": "no longer needed",
    "Other": "other",
}


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CancelOrderArgs(_Args):
    order_id: int
    note: str | None = Field(default=None, max_length=500)


class ReturnItem(_Args):
    order_item_id: int
    quantity: int = Field(ge=1)


class CreateReturnArgs(_Args):
    order_id: int
    items: list[ReturnItem] = Field(min_length=1)
    reason: ReturnReason
    comment: str | None = Field(default=None, max_length=1000)


class RequestRefundArgs(_Args):
    order_id: int
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    basis: RefundBasis
    explanation: str = Field(min_length=1, max_length=300)
    return_id: int | None = None
    order_item_ids: list[int] = []


ActionArgs = CancelOrderArgs | CreateReturnArgs | RequestRefundArgs

ARGS_MODELS: dict[ActionKind, type[ActionArgs]] = {
    "cancel_order": CancelOrderArgs,
    "create_return": CreateReturnArgs,
    "request_refund": RequestRefundArgs,
}


def money(value: Any) -> Decimal:
    """A JSON amount as an exact two-decimal Decimal."""
    return Decimal(str(value)).quantize(Decimal("0.01"))


def fmt(amount: Decimal) -> str:
    return f"${amount:,.2f}"


@dataclass
class PreparedAction:
    """An action with the shop data it is judged on, read just now."""

    kind: ActionKind
    args: ActionArgs
    order: JsonObject
    eligibility: JsonObject | None = None

    def item(self, order_item_id: int) -> JsonObject | None:
        return next(
            (
                i
                for i in self.order.get("items", [])
                if i["orderItemId"] == order_item_id
            ),
            None,
        )

    def summary(self) -> str:
        """What the customer is asked to confirm, in their terms."""
        order_id = self.order["id"]
        match self.args:
            case CancelOrderArgs():
                return (
                    f"Cancel order #{order_id} and refund it in full "
                    f"({fmt(money(self.order['refundable']))}) to the original payment method."
                )
            case CreateReturnArgs(items=items, reason=reason):
                parts = []
                for line in items:
                    item = self.item(line.order_item_id)
                    name = item["productName"] if item else f"item {line.order_item_id}"
                    parts.append(f"{line.quantity} x {name}")
                return (
                    f"Open a return on order #{order_id} for {', '.join(parts)} "
                    f"(reason: {RETURN_REASON_LABELS[reason]})."
                )
            case RequestRefundArgs(amount=amount, basis=basis, return_id=return_id):
                what = REFUND_BASIS_LABELS[basis].lower()
                if return_id is not None:
                    what += f" #{return_id}"
                return (
                    f"Refund {fmt(amount)} on order #{order_id} for the {what}, "
                    "to the original payment method."
                )


def parse_args(kind: ActionKind, arguments: dict[str, Any]) -> ActionArgs:
    """Validates the model's arguments (raises pydantic.ValidationError)."""
    return ARGS_MODELS[kind].model_validate(arguments)


async def prepare_action(
    kind: ActionKind, args: ActionArgs, shop: ShopClient
) -> PreparedAction:
    """Reads what the guard needs. Raises ShopApiError, e.g. OrderNotFound for another user's order."""
    order = await shop.get_order(args.order_id)
    eligibility = None
    if kind == "create_return":
        eligibility = await shop.get_return_eligibility(args.order_id)
    return PreparedAction(kind, args, order, eligibility)


async def perform_action(
    args: ActionArgs, shop: ShopClient, idempotency_key: str
) -> JsonObject:
    """Carries out a confirmed action. Raises ShopApiError when the shop refuses it."""
    match args:
        case CancelOrderArgs(order_id=order_id, note=note):
            return await shop.cancel_order(order_id, note=note)
        case CreateReturnArgs(
            order_id=order_id, items=items, reason=reason, comment=comment
        ):
            return await shop.create_return(
                order_id,
                [(i.order_item_id, i.quantity) for i in items],
                reason,
                idempotency_key=idempotency_key,
                comment=comment,
            )
        case RequestRefundArgs():
            return await shop.request_refund(
                args.order_id,
                args.amount,
                f"{REFUND_BASIS_LABELS[args.basis]}: {args.explanation}",
                idempotency_key=idempotency_key,
                return_id=args.return_id,
            )
