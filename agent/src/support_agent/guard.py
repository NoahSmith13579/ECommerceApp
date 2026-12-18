"""The policy guard: deterministic checks on an action before the customer is asked to confirm it, and
again just before it is carried out.

The shop enforces its hard limits itself (never refund past the order total, a return refunded at most
once). The guard adds the published policy the shop leaves to judgement, so a model that misreads the
policy, or a customer who argues, cannot move money it should not:

* Cancel only orders that have not shipped.
* Return only lines that are returnable for the reason given (delivered, within the window, final-sale
  items only when damaged or wrong).
* Refund a return once it is approved and, unless the item arrived damaged or wrong, back with us.
* Refund without a return only for damaged or wrong items that were delivered, or for a parcel that can be
  reported lost, and never more than those items are worth.

It is a pure function of the prepared action (the shop data read for it), so it is cheap to test.
Messages are written for the model: what to tell the customer and what to offer instead.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any

from .actions import (
    REFUND_BASIS_LABELS,
    CancelOrderArgs,
    CreateReturnArgs,
    PreparedAction,
    RequestRefundArgs,
    fmt,
    money,
)
from .shop_client import JsonObject

FINAL_SALE_OVERRIDE_REASONS = ("Damaged", "WrongItem")
ESCALATE = "If the customer wants an exception, offer escalate_to_human."


@dataclass(frozen=True)
class GuardVerdict:
    allowed: bool
    rule: str = "ok"
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


ALLOW = GuardVerdict(True)


def block(rule: str, message: str) -> GuardVerdict:
    return GuardVerdict(False, rule, message)


def check(action: PreparedAction) -> GuardVerdict:
    match action.args:
        case CancelOrderArgs():
            return _check_cancel(action.order)
        case CreateReturnArgs():
            return _check_return(action.args, action.eligibility or {})
        case RequestRefundArgs():
            return _check_refund(action.args, action.order)


def _check_cancel(order: JsonObject) -> GuardVerdict:
    status = order["status"]
    if status == "Cancelled":
        return block("AlreadyCancelled", f"Order #{order['id']} is already cancelled.")
    if not order.get("canCancel"):
        return block(
            "NotCancellable",
            f"Order #{order['id']} is {status}: it has shipped, so it can no longer be cancelled. "
            "Once it is delivered the customer can return what they don't want.",
        )
    return ALLOW


def _check_return(args: CreateReturnArgs, eligibility: JsonObject) -> GuardVerdict:
    lines = {line["orderItemId"]: line for line in eligibility.get("lines", [])}
    ids = [i.order_item_id for i in args.items]
    if len(set(ids)) != len(ids):
        return block(
            "DuplicateItem", "List each order item once, with its total quantity."
        )

    problems: list[str] = []
    for item in args.items:
        line = lines.get(item.order_item_id)
        if line is None:
            problems.append(
                f"order item {item.order_item_id} is not part of this order"
            )
            continue
        name, status = line["productName"], line["status"]
        if status == "NotDelivered":
            problems.append(f"{name} has not been delivered yet")
        elif status == "WindowExpired":
            problems.append(
                f"{name}: its return window ended on {line.get('returnBy')}"
            )
        elif status == "FullyReturned" or line["returnableQuantity"] == 0:
            problems.append(f"{name} has already been returned")
        elif status == "FinalSale" and args.reason not in FINAL_SALE_OVERRIDE_REASONS:
            problems.append(
                f"{name} is final sale (category {line.get('category')}): it can only be returned "
                "if it arrived damaged or is the wrong item"
            )
        elif item.quantity > line["returnableQuantity"]:
            problems.append(
                f"{name}: at most {line['returnableQuantity']} can be returned, not {item.quantity}"
            )
    if problems:
        return block(
            "NotReturnable", "Not returnable: " + "; ".join(problems) + ". " + ESCALATE
        )
    return ALLOW


def _check_refund(args: RequestRefundArgs, order: JsonObject) -> GuardVerdict:
    refundable = money(order["refundable"])
    if args.amount > refundable:
        return block(
            "ExceedsRefundable",
            f"At most {fmt(refundable)} can still be refunded on order #{order['id']}.",
        )
    if args.basis == "return":
        return _check_return_refund(args, order)
    if args.return_id is not None:
        return block("WrongBasis", "A refund for a return must use basis 'return'.")
    if args.basis == "lost_parcel":
        return _check_lost_parcel_refund(args, order)
    return _check_item_refund(args, order)


def _check_return_refund(args: RequestRefundArgs, order: JsonObject) -> GuardVerdict:
    if args.return_id is None:
        return block(
            "MissingReturn", "Give the return_id of the return being refunded."
        )
    ret = next((r for r in order.get("returns", []) if r["id"] == args.return_id), None)
    if ret is None:
        return block(
            "ReturnNotFound", f"Return #{args.return_id} is not part of this order."
        )
    if ret["status"] == "Refunded" or any(
        r.get("returnId") == ret["id"] and r["status"] != "Rejected"
        for r in order.get("refunds", [])
    ):
        return block(
            "ReturnAlreadyRefunded", f"Return #{ret['id']} has already been refunded."
        )
    if ret["status"] in ("Rejected", "Cancelled", "Requested"):
        return block(
            "ReturnNotApproved",
            f"Return #{ret['id']} is {ret['status']}, so it cannot be refunded.",
        )
    if ret["status"] == "Approved" and ret["reason"] not in FINAL_SALE_OVERRIDE_REASONS:
        return block(
            "ReturnNotReceived",
            f"Return #{ret['id']} is refunded once the item is back with us (refunds policy); it has "
            "not arrived yet. Tell the customer the refund follows when it does.",
        )
    value = _value(
        order, [(i["orderItemId"], i["quantity"]) for i in ret.get("items", [])]
    )
    if args.amount > value:
        return block(
            "ExceedsReturnValue",
            f"Return #{ret['id']} covers items worth {fmt(value)}; the refund cannot be more.",
        )
    return ALLOW


def _check_lost_parcel_refund(
    args: RequestRefundArgs, order: JsonObject
) -> GuardVerdict:
    shipments = order.get("shipments", [])
    lost = [s for s in shipments if s.get("canReportLost")]
    if not lost:
        pending = [
            f"shipment {s['id']} is {s['status']}, estimated {s.get('estimatedDelivery')}"
            for s in shipments
            if s["status"] != "Delivered"
        ]
        detail = "; ".join(pending) if pending else "every parcel was delivered"
        return block(
            "NotReportableLost",
            "No parcel on this order can be reported lost yet: that is possible only once it is far "
            f"enough past its estimated delivery date (see the shipping policy) ({detail}).",
        )
    if _already_refunded(order, "lost_parcel") > 0:
        return block(
            "AlreadyRefunded",
            "A lost-parcel refund was already made on this order. " + ESCALATE,
        )
    in_lost: dict[int, int] = {}
    for shipment in lost:
        for item in shipment.get("items", []):
            in_lost[item["orderItemId"]] = (
                in_lost.get(item["orderItemId"], 0) + item["quantity"]
            )
    wanted = args.order_item_ids or list(in_lost)
    outside = [i for i in wanted if i not in in_lost]
    if outside:
        return block(
            "NotInLostParcel",
            f"Order items {outside} are not in a parcel that can be reported lost.",
        )
    value = _value(order, [(i, in_lost[i]) for i in wanted])
    if args.amount > value:
        return block(
            "ExceedsItemValue",
            f"The items in the lost parcel are worth {fmt(value)}; refund at most that.",
        )
    return ALLOW


def _check_item_refund(args: RequestRefundArgs, order: JsonObject) -> GuardVerdict:
    label = REFUND_BASIS_LABELS[args.basis].lower()
    if not args.order_item_ids:
        return block(
            "MissingItems", f"Give the order_item_ids of the {label}s being refunded."
        )
    delivered = _delivered_quantities(order)
    not_delivered = [i for i in args.order_item_ids if delivered.get(i, 0) == 0]
    if not_delivered:
        return block(
            "NotDelivered",
            f"Order items {not_delivered} have not been delivered, so they cannot be refunded as a "
            f"{label}. If the parcel is late, check whether it can be reported lost.",
        )
    value = _value(order, [(i, delivered[i]) for i in args.order_item_ids])
    remaining = value - _already_refunded(order, args.basis)
    if args.amount > remaining:
        return block(
            "ExceedsItemValue",
            f"Those items are worth {fmt(value)} and {fmt(max(remaining, Decimal(0)))} of that is "
            "left to refund on this basis.",
        )
    return ALLOW


def _value(order: JsonObject, quantities: list[tuple[int, int]]) -> Decimal:
    prices = {i["orderItemId"]: money(i["unitPrice"]) for i in order.get("items", [])}
    return sum(
        (prices.get(item_id, Decimal(0)) * qty for item_id, qty in quantities),
        Decimal(0),
    )


def _delivered_quantities(order: JsonObject) -> dict[int, int]:
    delivered: dict[int, int] = {}
    for shipment in order.get("shipments", []):
        if shipment["status"] == "Delivered":
            for item in shipment.get("items", []):
                delivered[item["orderItemId"]] = (
                    delivered.get(item["orderItemId"], 0) + item["quantity"]
                )
    return delivered


def _already_refunded(order: JsonObject, basis: str) -> Decimal:
    prefix = REFUND_BASIS_LABELS[basis] + ":"
    return sum(
        (
            money(r["amount"])
            for r in order.get("refunds", [])
            if r["status"] != "Rejected" and str(r.get("reason", "")).startswith(prefix)
        ),
        Decimal(0),
    )
