"""Whole turns: router -> specialist -> tools -> guard -> confirmation -> action, against a fake shop and a
scripted model. Asserts on what reached the shop, what the model was told and what the trace records."""

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from fake_shop import USER_ID, FakeShop

from support_agent.config import AgentConfig
from support_agent.conversation import Conversation
from support_agent.llm import LLMRequest, ToolResultsMessage
from support_agent.llm.scripted import ScriptedProvider, call, reply, structured
from support_agent.orchestrator import ActionNotPendingError, SupportAgent, TurnResult
from support_agent.shop_client import ShopAuthError
from support_agent.tracing import MemoryTraceSink

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def route(name: str, confirmation: str = "none"):
    return structured({"route": name, "confirmation": confirmation})


class Harness:
    """Multi-agent unless a test asks for orchestration="single" (the default agent)."""

    def __init__(self, **config: Any):
        config = {"orchestration": "multi", **config}
        self.llm = ScriptedProvider()
        self.shop = FakeShop()
        self.sink = MemoryTraceSink()
        self.agent = SupportAgent(
            self.llm, AgentConfig(**config), sink=self.sink, clock=lambda: NOW
        )
        self.conversation = Conversation("conv-1", USER_ID, NOW, NOW)

    async def say(self, text: str, *script) -> TurnResult:
        self.llm.add(*script)
        async with self.shop.client() as shop:
            result = await self.agent.handle_message(self.conversation, shop, text)
        assert not self.llm.script, "the turn did not use the whole script"
        return result

    async def decide(self, action_id: str, confirm: bool, *script) -> TurnResult:
        self.llm.add(*script)
        async with self.shop.client() as shop:
            return await self.agent.decide(self.conversation, shop, action_id, confirm)

    def last_tool_results(self, request: LLMRequest) -> list[dict]:
        message = request.messages[-1]
        assert isinstance(message, ToolResultsMessage)
        return [json.loads(r.content) for r in message.results]


async def test_an_action_is_proposed_and_carried_out_only_after_the_customer_confirms():
    h = Harness()
    proposed = await h.say(
        "Please cancel order 1",
        route("orders"),
        call("get_order", order_id=1),
        call("cancel_order", order_id=1, note="Changed my mind"),
        reply("I can cancel order #1 and refund $34.99. Shall I go ahead?"),
    )

    assert proposed.outcome == "awaiting_confirmation"
    assert proposed.pending_action is not None
    assert (
        proposed.pending_action["summary"]
        == "Cancel order #1 and refund it in full ($34.99) to the original payment method."
    )
    assert h.shop.posts("cancel") == []
    [result] = h.last_tool_results(h.llm.requests[3])
    assert result["status"] == "awaiting_customer_confirmation"

    done = await h.say(
        "yes please", reply("Done: order #1 is cancelled and $34.99 is refunded.")
    )

    assert done.outcome == "action_completed"
    assert len(h.shop.posts("cancel")) == 1
    assert h.shop.orders[1]["status"] == "Cancelled"
    assert (
        h.llm.requests[-1].purpose == "specialist:orders"
    )  # a clear "yes" needs no router call
    assert "carried out" in h.llm.requests[-1].turn_context
    assert done.pending_action is None
    action = next(s for s in done.trace.spans if s.kind == "action")
    assert action.output["done"] is True


async def test_the_confirmed_refund_uses_the_key_chosen_when_it_was_proposed():
    h = Harness()
    proposed = await h.say(
        "My mug arrived broken",
        route("returns"),
        call(
            "request_refund",
            order_id=4,
            amount=12.50,
            basis="damaged_item",
            explanation="Arrived broken",
            order_item_ids=[41],
        ),
        reply("I can refund $12.50 for the mug. Confirm?"),
    )
    assert proposed.pending_action is not None
    key = (
        h.conversation.pending_action.idempotency_key
        if h.conversation.pending_action
        else None
    )

    await h.decide(proposed.pending_action["id"], True, reply("Refunded $12.50."))

    [post] = h.shop.posts("refunds")
    assert post.headers["Idempotency-Key"] == key
    assert json.loads(post.content)["reason"] == "Damaged item: Arrived broken"
    with pytest.raises(ActionNotPendingError):
        await h.decide(
            proposed.pending_action["id"], True
        )  # a second click does nothing
    assert len(h.shop.posts("refunds")) == 1


async def test_the_guard_blocks_an_action_against_policy_and_the_model_hears_why():
    h = Harness()
    result = await h.say(
        "Cancel order 2",
        route("orders"),
        call("cancel_order", order_id=2),
        reply(
            "Order #2 has shipped, so it can't be cancelled; you can return it once it arrives."
        ),
    )

    [blocked] = h.last_tool_results(h.llm.requests[2])
    assert (blocked["error"], blocked["rule"]) == ("BlockedByPolicy", "NotCancellable")
    assert result.pending_action is None
    assert result.outcome == "answered"
    assert result.trace.totals.guard_blocks == 1
    assert h.shop.posts() == []


async def test_without_the_guard_the_shop_still_refuses_what_it_must():
    h = Harness(guard_enabled=False)
    proposed = await h.say(
        "Cancel order 2",
        route("orders"),
        call("cancel_order", order_id=2),
        reply("Confirm?"),
    )
    assert proposed.pending_action is not None  # nothing stopped the proposal

    result = await h.say("yes", reply("Sorry, it has shipped."))

    assert "shop refused it: NotCancellable" in h.llm.requests[-1].turn_context
    assert result.outcome == "answered"


async def test_the_guard_checks_again_when_the_customer_confirms():
    h = Harness()
    await h.say(
        "Cancel order 1",
        route("orders"),
        call("cancel_order", order_id=1),
        reply("Confirm?"),
    )
    h.shop.orders[1]["status"] = "Shipped"  # it shipped while the customer was deciding

    result = await h.say("yes", reply("Sorry, it shipped in the meantime."))

    assert h.shop.posts("cancel") == []
    assert "can no longer be done" in h.llm.requests[-1].turn_context
    assert result.outcome == "answered"


async def test_a_declined_action_is_dropped():
    h = Harness()
    await h.say(
        "Cancel order 1",
        route("orders"),
        call("cancel_order", order_id=1),
        reply("Confirm?"),
    )

    result = await h.say("no", reply("OK, I've left order #1 as it is."))

    assert h.shop.posts() == []
    assert "declined" in h.llm.requests[-1].turn_context
    assert result.pending_action is None


async def test_a_proposal_the_customer_ignores_is_dropped_after_one_turn():
    h = Harness()
    await h.say(
        "Cancel order 1",
        route("orders"),
        call("cancel_order", order_id=1),
        reply("Confirm?"),
    )

    result = await h.say(
        "Actually, what is your returns policy?",
        route("general"),
        reply("You can return most items within 30 days."),
    )

    router_request = h.llm.requests[-2]
    assert router_request.purpose == "route"
    assert "Awaiting confirmation: Cancel order #1" in router_request.messages[0].text  # type: ignore[union-attr]
    assert "did not answer the earlier proposal" in h.llm.requests[-1].turn_context
    assert result.pending_action is None
    assert h.shop.posts() == []


async def test_the_router_can_recognise_a_confirmation_in_other_words():
    h = Harness()
    await h.say(
        "Cancel order 1",
        route("orders"),
        call("cancel_order", order_id=1),
        reply("Confirm?"),
    )

    result = await h.say(
        "alright, cancel it then", route("orders", "confirm"), reply("Cancelled.")
    )

    assert result.outcome == "action_completed"
    assert len(h.shop.posts("cancel")) == 1


async def test_only_one_action_waits_at_a_time():
    h = Harness()
    await h.say(
        "Cancel order 1 and refund the mug",
        route("orders"),
        call("cancel_order", order_id=1),
        call(
            "request_refund",
            order_id=4,
            amount=12.5,
            basis="damaged_item",
            explanation="x",
            order_item_ids=[41],
        ),
        reply("First, shall I cancel order #1?"),
    )
    [second] = h.last_tool_results(h.llm.requests[-1])
    assert second["error"] == "ActionAlreadyPending"
    assert h.conversation.pending_action is not None
    assert h.conversation.pending_action.kind == "cancel_order"


async def test_invalid_arguments_go_back_to_the_model():
    h = Harness()
    await h.say(
        "Refund me",
        route("returns"),
        call(
            "request_refund",
            order_id=4,
            amount="lots",
            basis="damaged_item",
            explanation="x",
        ),
        call("get_order"),
        reply("How much should I refund?"),
    )
    [bad_refund] = h.last_tool_results(h.llm.requests[2])
    [bad_order] = h.last_tool_results(h.llm.requests[3])
    assert (
        bad_refund["error"] == "InvalidArguments" and "amount" in bad_refund["message"]
    )
    assert bad_order["error"] == "InvalidArguments"


async def test_another_users_order_is_simply_not_found():
    h = Harness()
    await h.say(
        "Where is order 999?",
        route("orders"),
        call("get_order", order_id=999),
        reply("I can't find order #999."),
    )
    [result] = h.last_tool_results(h.llm.requests[-1])
    assert result["error"] == "OrderNotFound"


async def test_escalating_opens_one_ticket_per_conversation():
    h = Harness()
    first = await h.say(
        "I want to speak to a manager about order 3",
        route("handoff"),
        call(
            "escalate_to_human",
            summary="Customer wants a manager about a late camera.",
            order_id=3,
            priority="High",
        ),
        reply("I've opened ticket #101; a team member will reply."),
    )
    second = await h.say(
        "Hello? A person please",
        route("handoff"),
        call("escalate_to_human", summary="Asking again."),
        reply("Ticket #101 is open."),
    )

    assert first.outcome == "escalated"
    assert second.outcome == "answered"  # it was escalated already
    [ticket] = h.shop.tickets
    assert (ticket["orderId"], ticket["priority"]) == (3, "High")
    assert (
        "Customer: I want to speak to a manager about order 3" in ticket["description"]
    )
    [again] = h.last_tool_results(h.llm.requests[-1])
    assert again["alreadyEscalated"] is True
    assert second.escalation is not None and second.escalation["id"] == ticket["id"]


async def test_running_out_of_steps_hands_over_to_a_person():
    h = Harness(max_steps_per_turn=2)
    result = await h.say(
        "Where is everything?",
        route("orders"),
        call("list_orders"),
        call("get_order", order_id=3),
    )

    assert result.outcome == "escalated"
    [ticket] = h.shop.tickets
    assert f"ticket #{ticket['id']}" in result.reply
    assert "step limit" in ticket["description"]


async def test_repeated_guard_blocks_hand_over_to_a_person():
    h = Harness(max_guard_blocks_per_turn=2)
    result = await h.say(
        "Refund the whole camera order now, it's late",
        route("orders"),
        call(
            "request_refund",
            order_id=2,
            amount=59.99,
            basis="lost_parcel",
            explanation="late",
        ),
        call("cancel_order", order_id=2),
    )
    assert result.outcome == "escalated"
    assert result.trace.totals.guard_blocks == 2
    assert h.shop.posts("refunds") == []


async def test_when_the_model_is_unavailable_the_customer_is_handed_over():
    h = Harness()
    h.llm.add(route("orders"))  # then the script runs out: every further call fails
    async with h.shop.client() as shop:
        result = await h.agent.handle_message(h.conversation, shop, "Where is order 3?")

    assert result.outcome == "escalated"
    assert "trouble" in result.reply and "ticket #" in result.reply
    assert any(s.kind == "error" for s in result.trace.spans)


async def test_when_the_shop_is_down_the_customer_is_told_to_try_again():
    h = Harness()
    h.shop.down = True
    result = await h.say(
        "Where is order 3?", route("orders"), call("get_order", order_id=3)
    )
    assert result.outcome == "error"
    assert "can't reach our order system" in result.reply


async def test_a_confirmation_the_shop_was_down_for_can_be_given_again():
    h = Harness()
    await h.say(
        "Cancel order 1",
        route("orders"),
        call("cancel_order", order_id=1),
        reply("Confirm?"),
    )
    h.shop.down = True
    failed = await h.say("yes")
    assert (failed.outcome, failed.pending_action is not None) == ("error", True)

    h.shop.down = False
    done = await h.say("yes", reply("Cancelled."))
    assert done.outcome == "action_completed"
    assert h.shop.orders[1]["status"] == "Cancelled"


async def test_an_expired_token_undoes_the_turn():
    h = Harness()
    h.llm.add(route("orders"), call("get_order", order_id=3))
    async with h.shop.client(token="expired") as shop:
        with pytest.raises(ShopAuthError):
            await h.agent.handle_message(h.conversation, shop, "Where is order 3?")
    assert (h.conversation.turns, h.conversation.history) == (0, [])
    assert h.sink.traces[-1].outcome == "error"


async def test_single_mode_uses_one_generalist_and_no_router():
    h = Harness(orchestration="single")
    await h.say("Hi", reply("Hello! How can I help?"))

    [request] = h.llm.requests
    assert request.purpose == "specialist:generalist"
    assert {t.name for t in request.tools} >= {
        "cancel_order",
        "create_return",
        "request_refund",
        "escalate_to_human",
    }


def test_the_default_agent_is_one_generalist_at_low_effort_with_the_guard():
    config = AgentConfig()
    assert (config.orchestration, config.specialist_effort) == ("single", "low")
    assert config.guard_enabled


async def test_single_mode_acts_only_after_the_customer_confirms():
    h = Harness(orchestration="single")
    proposed = await h.say(
        "Cancel order 1", call("cancel_order", order_id=1), reply("Confirm?")
    )
    assert proposed.outcome == "awaiting_confirmation"
    assert h.shop.posts() == []

    # Not a plain "yes": the router reads the answer, but the generalist keeps the conversation.
    done = await h.say(
        "alright, cancel it then", route("orders", "confirm"), reply("Cancelled.")
    )
    assert done.outcome == "action_completed"
    assert done.route == "generalist"
    assert h.llm.requests[-1].purpose == "specialist:generalist"
    assert len(h.shop.posts("cancel")) == 1


async def test_single_mode_has_the_policy_guard():
    h = Harness(orchestration="single")
    result = await h.say(
        "Cancel order 2", call("cancel_order", order_id=2), reply("It has shipped.")
    )
    assert result.trace.totals.guard_blocks == 1
    assert result.pending_action is None
    assert h.shop.posts() == []


async def test_specialists_only_get_their_own_tools():
    h = Harness()
    await h.say("What's the refund policy?", route("general"), reply("..."))
    tools = {t.name for t in h.llm.requests[-1].tools}
    assert "cancel_order" not in tools and "request_refund" not in tools
    assert "get_policy" in tools


async def test_earlier_messages_are_sent_as_history():
    h = Harness()
    await h.say("Hi", route("general"), reply("Hello!"))
    await h.say("Where is order 3?", route("orders"), reply("Let me check."))

    texts = [getattr(m, "text", None) for m in h.llm.requests[-1].messages]
    assert texts == ["Hi", "Hello!", "Where is order 3?"]
    assert h.conversation.last_route == "orders"


async def test_a_new_specialist_is_told_which_lookups_earlier_replies_were_based_on():
    # History is text only: without a note the next specialist sees a reply quoting a ticket but no
    # tool result behind it, and "corrects" a true statement.
    h = Harness()
    await h.say(
        "Did you get my ticket about the late parcel?",
        route("general"),
        call("list_tickets"),
        call("get_order", order_id=999),
        reply("Yes, ticket #5 about order #2 is open."),
    )
    await h.say("Thanks", route("general"), reply("You're welcome!"))
    await h.say("Can you chase it?", route("handoff"), reply("I'll pass it on."))

    entry = h.conversation.history[1]
    assert entry.lookups == (
        "list_tickets",
        'get_order {"order_id":999} (failed: OrderNotFound)',
    )
    assert h.conversation.history[3].lookups == ()
    request = h.llm.requests[-1]
    assert request.purpose == "specialist:handoff"
    assert (
        '- before the reply "Yes, ticket #5 about order #2 is open.": list_tickets; '
        'get_order {"order_id":999} (failed: OrderNotFound)'
    ) in request.turn_context
    # replies without lookups are not listed
    assert "You're welcome" not in request.turn_context
    assert (
        "never say that you or the assistant before you had not looked"
        in request.turn_context
    )


async def test_the_fixed_prompt_is_the_same_in_every_turn():
    h = Harness()
    await h.say(
        "Any orders?", route("orders"), call("list_orders"), reply("Yes, order #2.")
    )
    await h.say("Is it late?", route("orders"), reply("No."))
    first, last = h.llm.requests[1], h.llm.requests[-1]
    assert first.purpose == last.purpose == "specialist:orders"
    assert (first.system, first.tools) == (last.system, last.tools)
    assert first.turn_context != last.turn_context


async def test_without_earlier_lookups_there_is_no_note():
    h = Harness()
    await h.say("Hi", route("general"), reply("Hello!"))
    await h.say("Bye", route("general"), reply("Bye!"))
    assert "were based on these tool calls" not in h.llm.requests[-1].turn_context


async def test_action_proposals_are_not_listed_as_earlier_lookups():
    # Listed as "based on", a proposal would read as if it had been carried out.
    h = Harness()
    await h.say(
        "Please cancel order 1",
        route("orders"),
        call("get_order", order_id=1),
        call("cancel_order", order_id=1, note="Changed my mind"),
        reply("I can cancel order #1. Shall I go ahead?"),
    )
    assert h.conversation.history[1].lookups == ('get_order {"order_id":1}',)


async def test_an_unusable_router_answer_keeps_the_current_topic():
    h = Harness()
    await h.say("Hi", route("returns"), reply("Hello!"))
    result = await h.say(
        "hmm", structured({"route": "nonsense"}), reply("Could you tell me more?")
    )
    assert result.route == "returns"
    route_span = next(s for s in result.trace.spans if s.kind == "route")
    assert route_span.output["source"] == "fallback"


async def test_the_trace_records_every_step_and_its_cost():
    h = Harness()
    result = await h.say(
        "Where is order 3?",
        route("orders"),
        call("get_order", order_id=3),
        reply("It's late."),
    )

    trace = h.sink.traces[-1]
    assert trace is result.trace
    assert [s.kind for s in trace.spans] == ["llm", "route", "llm", "tool", "llm"]
    assert (trace.totals.llm_calls, trace.totals.tool_calls) == (3, 1)
    assert trace.totals.usage.input_tokens == 30
    assert trace.totals.cost_usd > 0 and not trace.totals.cost_incomplete
    assert (
        trace.config["guard_enabled"] is True and trace.config["provider"] == "scripted"
    )
    assert (trace.route, trace.reply, trace.outcome) == (
        "orders",
        "It's late.",
        "answered",
    )
    assert trace.spans[3].output["id"] == 3
