"""The HTTP API: token handling, conversation ownership, turns and the confirm/decline endpoint."""

from datetime import UTC, datetime

import pytest
from fake_shop import TOKEN, FakeShop, make_token
from fastapi.testclient import TestClient

from support_agent.app import create_app, token_subject
from support_agent.config import Settings
from support_agent.llm.scripted import ScriptedProvider, call, reply, structured
from support_agent.tracing import MemoryTraceSink

AUTH = {"Authorization": f"Bearer {TOKEN}"}


class Api:
    def __init__(self, **settings):
        settings = {"orchestration": "multi", **settings}
        self.llm = ScriptedProvider()
        self.shop = FakeShop()
        self.sink = MemoryTraceSink()
        app = create_app(
            Settings(trace_dir=None, **settings),
            llm=self.llm,
            shop_factory=lambda token: self.shop.client(token),
            trace_sink=self.sink,
            clock=lambda: datetime(2026, 12, 18, tzinfo=UTC),
        )
        self.http = TestClient(app)

    def start(self) -> str:
        response = self.http.post("/conversations", headers=AUTH)
        assert response.status_code == 201, response.text
        return response.json()["conversation_id"]

    def say(self, conversation_id: str, text: str, *script, headers=AUTH):
        self.llm.add(*script)
        return self.http.post(
            f"/conversations/{conversation_id}/messages",
            json={"message": text},
            headers=headers,
        )


def route(name: str):
    return structured({"route": name, "confirmation": "none"})


def test_health():
    assert Api().http.get("/health").json() == {"status": "ok"}


@pytest.mark.parametrize(
    ("headers", "error"),
    [
        ({}, "TokenRequired"),
        ({"Authorization": "Basic abc"}, "TokenRequired"),
        ({"Authorization": "Bearer not-a-jwt"}, "TokenInvalid"),
    ],
)
def test_requests_need_an_agent_token(headers, error):
    response = Api().http.post("/conversations", headers=headers)
    assert response.status_code == 401
    assert response.json()["error"] == error


def test_a_token_the_shop_refuses_is_rejected_before_any_work():
    api = Api()
    response = api.http.post(
        "/conversations", headers={"Authorization": f"Bearer {make_token('someone')}"}
    )
    assert response.status_code == 401
    assert response.json()["error"] == "TokenInvalid"


def test_a_turn_returns_the_reply_and_hides_the_trace_by_default():
    api = Api()
    conversation_id = api.start()
    response = api.say(
        conversation_id,
        "Where is order 3?",
        route("orders"),
        call("get_order", order_id=3),
        reply("Order #3 is late."),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["reply"], body["route"], body["outcome"], body["turn"]) == (
        "Order #3 is late.",
        "orders",
        "answered",
        1,
    )
    assert body["trace"] is None
    assert body["trace_id"] == api.sink.traces[0].trace_id


def test_traces_can_be_exposed_for_development():
    api = Api(expose_traces=True)
    body = api.say(api.start(), "Hi", route("general"), reply("Hello!")).json()
    assert [s["kind"] for s in body["trace"]["spans"]] == ["llm", "route", "llm"]
    assert "anthropic_api_key" not in body["trace"]["config"]


def test_another_users_conversation_is_not_found():
    api = Api()
    conversation_id = api.start()
    other = {"Authorization": f"Bearer {make_token('user-2')}"}
    response = api.say(conversation_id, "Hi", headers=other)
    assert response.status_code == 404
    assert response.json()["error"] == "ConversationNotFound"
    assert api.say("no-such-conversation", "Hi").status_code == 404


def test_the_customer_confirms_a_proposed_action_with_its_id():
    api = Api()
    conversation_id = api.start()
    proposed = api.say(
        conversation_id,
        "Cancel order 1",
        route("orders"),
        call("cancel_order", order_id=1),
        reply("Confirm?"),
    ).json()
    action_id = proposed["pending_action"]["id"]
    assert proposed["outcome"] == "awaiting_confirmation"

    wrong = api.http.post(
        f"/conversations/{conversation_id}/actions/other-id",
        json={"decision": "confirm"},
        headers=AUTH,
    )
    assert wrong.status_code == 409

    api.llm.add(reply("Cancelled and refunded."))
    done = api.http.post(
        f"/conversations/{conversation_id}/actions/{action_id}",
        json={"decision": "confirm"},
        headers=AUTH,
    )
    assert done.status_code == 200, done.text
    assert done.json()["outcome"] == "action_completed"
    assert len(api.shop.posts("cancel")) == 1

    again = api.http.post(
        f"/conversations/{conversation_id}/actions/{action_id}",
        json={"decision": "confirm"},
        headers=AUTH,
    )
    assert again.status_code == 409


def test_a_shop_that_is_down_answers_503():
    api = Api()
    api.shop.down = True
    response = api.http.post("/conversations", headers=AUTH)
    assert response.status_code == 503
    assert response.json()["error"] == "ShopUnavailable"


def test_messages_are_validated():
    api = Api()
    conversation_id = api.start()
    assert api.say(conversation_id, "").status_code == 422
    assert api.say(conversation_id, "x" * 2001).status_code == 422


def test_token_subject_reads_the_sub_claim():
    assert token_subject(TOKEN) == "user-1"
    assert token_subject("a.b") is None
    assert token_subject("a.!!!.c") is None
