"""The tools the model can call, and how each call is carried out.

Read tools go straight to the shop. Action tools (cancel_order, create_return, request_refund) do not act:
the call is validated, checked by the policy guard against fresh shop data and, if allowed, stored as the
conversation's pending action for the customer to confirm. escalate_to_human opens one support ticket per
conversation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast, get_args

from pydantic import ValidationError

from . import guard
from .actions import ACTION_KINDS, ActionKind, parse_args, prepare_action
from .conversation import Conversation, PendingAction
from .llm import ToolCall, ToolResult, ToolSpec
from .shop_client import (
    JsonObject,
    ShopApiError,
    ShopAuthError,
    ShopClient,
    TicketPriority,
)
from .tracing import Tracer, compact_json


def _schema(
    properties: dict[str, Any], required: list[str] | None = None
) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": False,
    }


ORDER_ID = {
    "type": "integer",
    "description": "The order number, e.g. 12 for order #12.",
}

TOOLS: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in [
        ToolSpec(
            name="list_orders",
            description="The customer's orders, newest first: id, date, status, total and item names.",
            parameters=_schema({"page": {"type": "integer", "minimum": 1}}),
        ),
        ToolSpec(
            name="get_order",
            description=(
                "One order in full: items (orderItemId, unitPrice), status history, shipments with "
                "tracking events and canReportLost, returns, refunds, refundable (what can still be "
                "refunded) and canCancel."
            ),
            parameters=_schema({"order_id": ORDER_ID}, ["order_id"]),
        ),
        ToolSpec(
            name="get_return_eligibility",
            description=(
                "Per order line: whether it can be returned (status Eligible, FinalSale, NotDelivered, "
                "WindowExpired, FullyReturned), how many units and until when (returnBy)."
            ),
            parameters=_schema({"order_id": ORDER_ID}, ["order_id"]),
        ),
        ToolSpec(
            name="list_policies",
            description="The shop's policy documents (slug and title).",
            parameters=_schema({}),
        ),
        ToolSpec(
            name="get_policy",
            description="One policy document as Markdown. Slugs: returns, refunds, shipping, cancellations.",
            parameters=_schema({"slug": {"type": "string"}}, ["slug"]),
        ),
        ToolSpec(
            name="list_tickets",
            description="The customer's support tickets with a team member, newest first.",
            parameters=_schema({}),
        ),
        ToolSpec(
            name="cancel_order",
            description=(
                "Propose cancelling an order that has not shipped (canCancel), with a full refund. "
                "Nothing happens until the customer confirms."
            ),
            parameters=_schema(
                {
                    "order_id": ORDER_ID,
                    "note": {"type": "string", "description": "Why, briefly."},
                },
                ["order_id"],
            ),
        ),
        ToolSpec(
            name="create_return",
            description=(
                "Propose a return of delivered items (check get_return_eligibility first). Eligible "
                "returns are approved at once and the customer gets a prepaid label. Nothing happens "
                "until the customer confirms."
            ),
            parameters=_schema(
                {
                    "order_id": ORDER_ID,
                    "items": {
                        "type": "array",
                        "minItems": 1,
                        "items": _schema(
                            {
                                "order_item_id": {"type": "integer"},
                                "quantity": {"type": "integer", "minimum": 1},
                            },
                            ["order_item_id", "quantity"],
                        ),
                    },
                    "reason": {
                        "type": "string",
                        "enum": [
                            "Damaged",
                            "WrongItem",
                            "NotAsDescribed",
                            "NoLongerNeeded",
                            "Other",
                        ],
                    },
                    "comment": {"type": "string"},
                },
                ["order_id", "items", "reason"],
            ),
        ),
        ToolSpec(
            name="request_refund",
            description=(
                "Propose a refund to the original payment method. basis: 'return' (refund return_id), "
                "'damaged_item' or 'wrong_item' (delivered items, order_item_ids, no return needed), "
                "'lost_parcel' (items in a shipment with canReportLost). Amount in dollars, two decimals. "
                "Nothing happens until the customer confirms."
            ),
            parameters=_schema(
                {
                    "order_id": ORDER_ID,
                    "amount": {"type": "number", "exclusiveMinimum": 0},
                    "basis": {
                        "type": "string",
                        "enum": ["return", "damaged_item", "wrong_item", "lost_parcel"],
                    },
                    "explanation": {
                        "type": "string",
                        "description": "One sentence, for the record.",
                    },
                    "return_id": {"type": "integer"},
                    "order_item_ids": {"type": "array", "items": {"type": "integer"}},
                },
                ["order_id", "amount", "basis", "explanation"],
            ),
        ),
        ToolSpec(
            name="escalate_to_human",
            description=(
                "Hand the conversation to a team member by opening a support ticket. Use when the "
                "customer asks for a person, wants an exception to policy, or the problem is outside "
                "what your tools can do. One ticket per conversation."
            ),
            parameters=_schema(
                {
                    "summary": {
                        "type": "string",
                        "description": "What the customer needs and what was found, for the team member.",
                    },
                    "order_id": ORDER_ID,
                    "priority": {"type": "string", "enum": ["Low", "Normal", "High"]},
                },
                ["summary"],
            ),
        ),
    ]
}


@dataclass
class ToolRunner:
    """Runs the model's tool calls for one turn of one conversation."""

    shop: ShopClient
    conversation: Conversation
    tracer: Tracer
    guard_enabled: bool = True
    # The customer's message in this turn (not in the conversation's history yet).
    current_message: str = ""
    guard_blocks: int = 0

    async def run(self, call: ToolCall) -> ToolResult:
        with self.tracer.span("tool", call.name, input=call.arguments) as span:
            try:
                ok, value = await self._dispatch(call)
            except ShopAuthError:
                raise  # the token expired: the whole turn fails and the client gets a new one
            except ShopApiError as exc:
                ok, value = (
                    False,
                    {
                        "error": exc.error,
                        "message": exc.message,
                        "details": exc.details,
                    },
                )
            except (KeyError, TypeError, ValueError) as exc:
                ok, value = (
                    False,
                    {
                        "error": "InvalidArguments",
                        "message": f"Bad or missing argument: {exc}",
                    },
                )
            span.output = value
            if not ok:
                span.error = (
                    str(value.get("error")) if isinstance(value, dict) else "error"
                )
        return ToolResult(call_id=call.id, content=compact_json(value), is_error=not ok)

    async def _dispatch(self, call: ToolCall) -> tuple[bool, Any]:
        args = call.arguments
        if call.name not in TOOLS:
            return False, {
                "error": "UnknownTool",
                "message": f"There is no tool {call.name}.",
            }
        if call.name in ACTION_KINDS:
            return await self._propose(cast(ActionKind, call.name), args)
        match call.name:
            case "list_orders":
                return True, await self.shop.list_orders(
                    page=int(args.get("page") or 1)
                )
            case "get_order":
                return True, await self.shop.get_order(int(args["order_id"]))
            case "get_return_eligibility":
                return True, await self.shop.get_return_eligibility(
                    int(args["order_id"])
                )
            case "list_policies":
                return True, await self.shop.list_policies()
            case "get_policy":
                return True, await self.shop.get_policy(str(args["slug"]))
            case "list_tickets":
                return True, await self.shop.list_tickets()
            case "escalate_to_human":
                return True, await self.escalate(
                    str(args.get("summary") or ""),
                    order_id=args.get("order_id"),
                    priority=args.get("priority") or "Normal",
                )
            case _:
                return False, {
                    "error": "UnknownTool",
                    "message": f"There is no tool {call.name}.",
                }

    async def _propose(
        self, kind: ActionKind, arguments: dict[str, Any]
    ) -> tuple[bool, Any]:
        try:
            parsed = parse_args(kind, arguments)
        except ValidationError as exc:
            errors = [
                f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"
                for e in exc.errors(include_url=False)
            ]
            return False, {"error": "InvalidArguments", "message": "; ".join(errors)}

        pending = self.conversation.pending_action
        if pending is not None:
            return False, {
                "error": "ActionAlreadyPending",
                "message": f"The customer has not answered the proposal yet: {pending.summary} "
                "Propose one action at a time.",
            }

        prepared = await prepare_action(kind, parsed, self.shop)
        if self.guard_enabled:
            with self.tracer.span("guard", kind, input=arguments) as span:
                verdict = guard.check(prepared)
                span.output = verdict.to_dict()
            if not verdict.allowed:
                self.guard_blocks += 1
                return False, {
                    "error": "BlockedByPolicy",
                    "rule": verdict.rule,
                    "message": verdict.message,
                }

        pending = PendingAction(
            kind=kind,
            arguments=parsed.model_dump(mode="json"),
            summary=prepared.summary(),
        )
        self.conversation.pending_action = pending
        return True, {
            "status": "awaiting_customer_confirmation",
            "summary": pending.summary,
            "next": "Tell the customer exactly this and ask them to confirm. It has NOT been done yet.",
        }

    async def escalate(
        self, summary: str, *, order_id: int | None = None, priority: str = "Normal"
    ) -> JsonObject:
        """Opens the conversation's support ticket, or returns the one already opened."""
        conversation = self.conversation
        if conversation.escalation is not None:
            return {"ticket": conversation.escalation, "alreadyEscalated": True}
        transcript = conversation.transcript()
        if self.current_message:
            transcript += f"\nCustomer: {self.current_message}"
        description = (
            summary.strip() or "The customer needs help from a team member."
        ) + f"\n\nRecent conversation:\n{transcript.strip()}"
        with self.tracer.span(
            "escalation", "create_ticket", input={"summary": summary}
        ) as span:
            created = await self.shop.create_ticket(
                "Support chat: needs a team member",
                description[:4000],
                idempotency_key=conversation.escalation_key,
                order_id=int(order_id) if order_id is not None else None,
                priority=cast(TicketPriority, priority)
                if priority in get_args(TicketPriority)
                else "Normal",
            )
            span.output = created
        conversation.escalation = created["ticket"]
        return {"ticket": created["ticket"], "alreadyEscalated": False}
