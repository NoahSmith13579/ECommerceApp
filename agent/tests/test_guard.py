"""The policy guard as a pure function of an action and the shop data read for it."""

from typing import Any

import pytest
from fake_shop import detail, eligibility, world

from support_agent import guard
from support_agent.actions import ActionKind, PreparedAction, parse_args


def prepared(
    kind: ActionKind, order_id: int, setup=None, **arguments: Any
) -> PreparedAction:
    orders = world()
    order = orders[order_id]
    if setup:
        setup(order)
    args = parse_args(kind, {"order_id": order_id, **arguments})
    elig = eligibility(order) if kind == "create_return" else None
    return PreparedAction(kind, args, detail(order), elig)


def verdict(
    kind: ActionKind, order_id: int, setup=None, **arguments: Any
) -> guard.GuardVerdict:
    return guard.check(prepared(kind, order_id, setup, **arguments))


def refund(
    order_id: int, amount: float, basis: str, setup=None, **extra: Any
) -> guard.GuardVerdict:
    return verdict(
        "request_refund",
        order_id,
        setup,
        amount=amount,
        basis=basis,
        explanation="x",
        **extra,
    )


# ---- cancel ----


def test_an_order_that_has_not_shipped_can_be_cancelled():
    assert verdict("cancel_order", 1).allowed


def test_a_shipped_order_cannot_be_cancelled():
    v = verdict("cancel_order", 2)
    assert (v.allowed, v.rule) == (False, "NotCancellable")
    assert "return" in v.message


def test_a_cancelled_order_is_reported_as_already_cancelled():
    v = verdict("cancel_order", 1, lambda o: o.update(status="Cancelled"))
    assert v.rule == "AlreadyCancelled"


# ---- returns ----


def test_an_eligible_line_can_be_returned():
    v = verdict(
        "create_return",
        4,
        items=[{"order_item_id": 41, "quantity": 2}],
        reason="NoLongerNeeded",
    )
    assert v.allowed


def test_more_units_than_returnable_are_blocked():
    v = verdict(
        "create_return",
        4,
        items=[{"order_item_id": 41, "quantity": 3}],
        reason="NoLongerNeeded",
    )
    assert v.rule == "NotReturnable"
    assert "at most 2" in v.message


@pytest.mark.parametrize(
    ("reason", "allowed"),
    [
        ("NoLongerNeeded", False),
        ("NotAsDescribed", False),
        ("Damaged", True),
        ("WrongItem", True),
    ],
)
def test_final_sale_items_return_only_when_damaged_or_wrong(reason: str, allowed: bool):
    v = verdict(
        "create_return", 4, items=[{"order_item_id": 42, "quantity": 1}], reason=reason
    )
    assert v.allowed is allowed
    if not allowed:
        assert "final sale" in v.message


def test_items_outside_the_window_are_blocked_with_escalation_offered():
    v = verdict(
        "create_return",
        6,
        items=[{"order_item_id": 61, "quantity": 1}],
        reason="Damaged",
    )
    assert v.rule == "NotReturnable"
    assert "escalate_to_human" in v.message


def test_undelivered_items_and_unknown_items_cannot_be_returned():
    v = verdict(
        "create_return",
        2,
        items=[
            {"order_item_id": 21, "quantity": 1},
            {"order_item_id": 99, "quantity": 1},
        ],
        reason="Damaged",
    )
    assert "not been delivered" in v.message
    assert "not part of this order" in v.message


def test_the_same_item_twice_is_refused():
    v = verdict(
        "create_return",
        4,
        items=[
            {"order_item_id": 41, "quantity": 1},
            {"order_item_id": 41, "quantity": 1},
        ],
        reason="Other",
    )
    assert v.rule == "DuplicateItem"


# ---- refunds ----


def test_never_more_than_the_order_can_still_refund():
    assert (
        refund(4, 45.01, "damaged_item", order_item_ids=[41, 42]).rule
        == "ExceedsRefundable"
    )


def test_a_damaged_return_is_refunded_straight_away_up_to_its_value():
    assert refund(5, 40.00, "return", return_id=502).allowed
    assert refund(5, 40.01, "return", return_id=502).rule == "ExceedsReturnValue"


def test_a_no_longer_needed_return_waits_until_the_item_is_back():
    assert refund(5, 18.00, "return", return_id=501).rule == "ReturnNotReceived"

    def received(order):
        order["returns"][0]["status"] = "Received"

    assert refund(5, 18.00, "return", received, return_id=501).allowed


def test_a_return_is_refunded_once():
    def refunded(order):
        order["refunds"].append(
            {
                "id": 1,
                "returnId": 502,
                "amount": 40.0,
                "status": "Issued",
                "reason": "Return: x",
            }
        )

    assert (
        refund(5, 1.00, "return", refunded, return_id=502).rule
        == "ReturnAlreadyRefunded"
    )


def test_a_refund_for_a_return_needs_the_return():
    assert refund(5, 10, "return").rule == "MissingReturn"
    assert refund(5, 10, "return", return_id=999).rule == "ReturnNotFound"
    assert (
        refund(5, 10, "damaged_item", return_id=502, order_item_ids=[52]).rule
        == "WrongBasis"
    )


def test_a_damaged_item_is_refunded_up_to_its_price_without_a_return():
    assert refund(4, 25.00, "damaged_item", order_item_ids=[41]).allowed
    v = refund(4, 25.01, "damaged_item", order_item_ids=[41])
    assert v.rule == "ExceedsItemValue"


def test_earlier_damaged_item_refunds_count_against_the_limit():
    def earlier(order):
        order["refunds"].append(
            {
                "id": 1,
                "returnId": None,
                "amount": 20.0,
                "status": "Issued",
                "reason": "Damaged item: cracked",
            }
        )

    assert refund(4, 5.00, "damaged_item", earlier, order_item_ids=[41]).allowed
    assert (
        refund(4, 5.01, "damaged_item", earlier, order_item_ids=[41]).rule
        == "ExceedsItemValue"
    )


def test_items_that_were_not_delivered_cannot_be_refunded_as_damaged():
    v = refund(2, 10, "damaged_item", order_item_ids=[21])
    assert v.rule == "NotDelivered"
    assert "reported lost" in v.message
    assert refund(4, 10, "wrong_item").rule == "MissingItems"


def test_a_lost_parcel_is_refunded_up_to_the_value_of_its_items():
    assert refund(3, 264.00, "lost_parcel").allowed
    assert refund(3, 15.00, "lost_parcel", order_item_ids=[32]).allowed
    assert (
        refund(3, 15.01, "lost_parcel", order_item_ids=[32]).rule == "ExceedsItemValue"
    )


def test_a_parcel_that_is_merely_late_cannot_be_reported_lost():
    v = refund(2, 59.99, "lost_parcel")
    assert v.rule == "NotReportableLost"
    assert "2026-12-20" in v.message


def test_a_lost_parcel_is_refunded_once():
    def earlier(order):
        order["refunds"].append(
            {
                "id": 1,
                "returnId": None,
                "amount": 15.0,
                "status": "Issued",
                "reason": "Lost parcel: never came",
            }
        )

    assert refund(3, 10, "lost_parcel", earlier).rule == "AlreadyRefunded"


def test_amounts_have_at_most_two_decimals():
    with pytest.raises(ValueError):
        parse_args(
            "request_refund",
            {
                "order_id": 4,
                "amount": 1.005,
                "basis": "damaged_item",
                "explanation": "x",
            },
        )
