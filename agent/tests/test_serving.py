"""The service as the chat widget meets it: CORS, rate limits, budget caps, conversation length."""

from datetime import UTC, datetime, timedelta

from fake_shop import TOKEN, FakeShop, make_token
from fastapi.testclient import TestClient

from support_agent.app import create_app
from support_agent.config import Settings
from support_agent.llm.scripted import ScriptedProvider, reply, structured
from support_agent.tracing import MemoryTraceSink

AUTH = {"Authorization": f"Bearer {TOKEN}"}
SHOP_ORIGIN = "https://shop.example"


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


class Api:
    def __init__(self, **settings):
        defaults = {
            "trace_dir": None,
            "trace_log": False,
            "daily_budget_usd": None,
            "user_daily_budget_usd": None,
        }
        self.clock = Clock()
        self.llm = ScriptedProvider()
        self.shop = FakeShop()
        # A shop per extra user's token; any other token goes to self.shop.
        self.shops: dict[str, FakeShop] = {}
        self.sink = MemoryTraceSink()
        self.app = create_app(
            Settings(**{**defaults, **settings}),
            llm=self.llm,
            shop_factory=lambda token: self.shops.get(token, self.shop).client(token),
            trace_sink=self.sink,
            clock=self.clock,
        )
        self.http = TestClient(self.app)

    def start(self, headers=AUTH):
        return self.http.post("/conversations", headers=headers)

    def say(self, conversation_id: str, text: str = "Hi", headers=AUTH):
        self.llm.add(
            structured({"route": "general", "confirmation": "none"}), reply("Hello!")
        )
        return self.http.post(
            f"/conversations/{conversation_id}/messages",
            json={"message": text},
            headers=headers,
        )


def assert_refused(response, status: int, error: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["error"] == error
    assert response.json()["message"]


# ---- CORS ----


def test_the_shop_origin_may_call_the_service():
    api = Api(allowed_origins=[SHOP_ORIGIN])
    preflight = api.http.options(
        "/conversations",
        headers={
            "Origin": SHOP_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == SHOP_ORIGIN
    assert "access-control-allow-credentials" not in preflight.headers

    response = api.http.post("/conversations", headers={**AUTH, "Origin": SHOP_ORIGIN})
    assert response.headers["access-control-allow-origin"] == SHOP_ORIGIN


def test_other_origins_get_no_cors_headers():
    api = Api(allowed_origins=[SHOP_ORIGIN])
    preflight = api.http.options(
        "/conversations",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in preflight.headers


# ---- Rate limits ----


def test_a_user_sending_too_fast_is_told_when_to_retry():
    api = Api(user_messages_per_minute=2)
    conversation_id = api.start().json()["conversation_id"]
    assert api.say(conversation_id).status_code == 200
    assert api.say(conversation_id).status_code == 200

    refused = api.say(conversation_id)
    assert_refused(refused, 429, "RateLimited")
    assert refused.headers["retry-after"] == "60"
    assert len(api.sink.traces) == 2  # no model call for the refused turn

    api.clock.now += timedelta(minutes=1)
    api.llm.script.clear()
    assert api.say(conversation_id).status_code == 200


def test_the_user_limit_is_per_user():
    api = Api(user_messages_per_minute=1)
    other_token = make_token("user-2")
    api.shops[other_token] = FakeShop(other_token)
    other = {"Authorization": f"Bearer {other_token}"}
    mine = api.start().json()["conversation_id"]
    assert api.say(mine).status_code == 200
    assert_refused(api.say(mine), 429, "RateLimited")
    api.llm.script.clear()

    theirs = api.start(headers=other).json()["conversation_id"]
    assert api.say(theirs, headers=other).status_code == 200


def test_starting_conversations_is_limited_per_user():
    api = Api(user_conversations_per_hour=2)
    assert api.start().status_code == 201
    assert api.start().status_code == 201
    assert_refused(api.start(), 429, "RateLimited")


def test_one_client_address_is_limited_before_the_token_is_even_checked():
    api = Api(ip_requests_per_minute=2)
    bad = {"Authorization": f"Bearer {make_token('stranger')}"}
    assert api.start(headers=bad).status_code == 401
    assert api.start(headers=bad).status_code == 401
    assert_refused(api.start(headers=bad), 429, "RateLimited")
    assert_refused(api.start(), 429, "RateLimited")  # same address, valid token


def test_behind_a_proxy_the_client_is_the_address_it_appended():
    api = Api(ip_requests_per_minute=1, trusted_proxy_hops=1)

    def start_from(forwarded_for: str):
        return api.start(headers={**AUTH, "X-Forwarded-For": forwarded_for})

    assert start_from("10.0.0.1").status_code == 201
    assert_refused(start_from("10.0.0.1"), 429, "RateLimited")
    # A made-up address in front does not give the same client a new allowance...
    assert_refused(start_from("1.2.3.4, 10.0.0.1"), 429, "RateLimited")
    # ...but a different client is counted apart.
    assert start_from("10.0.0.2").status_code == 201


def test_without_trusted_proxies_the_forwarded_header_is_ignored():
    api = Api(ip_requests_per_minute=1)
    assert api.start(headers={**AUTH, "X-Forwarded-For": "1.1.1.1"}).status_code == 201
    refused = api.start(headers={**AUTH, "X-Forwarded-For": "2.2.2.2"})
    assert_refused(refused, 429, "RateLimited")


# ---- Budget caps ----


def test_a_user_over_their_daily_budget_is_refused_until_midnight():
    api = Api(user_daily_budget_usd=0.000001)  # one scripted turn costs more than this
    conversation_id = api.start().json()["conversation_id"]
    assert api.say(conversation_id).status_code == 200
    assert api.app.state.ledger.spent("user-1") > 0

    refused = api.say(conversation_id)
    assert_refused(refused, 429, "UserBudgetExhausted")
    assert refused.headers["retry-after"] == str(12 * 3600)
    assert_refused(api.start(), 429, "UserBudgetExhausted")

    api.clock.now += timedelta(
        hours=12
    )  # midnight UTC (the old conversation has expired)
    api.llm.script.clear()
    assert api.say(api.start().json()["conversation_id"]).status_code == 200


def test_the_service_budget_stops_everyone_with_503():
    api = Api(daily_budget_usd=0.000001)
    conversation_id = api.start().json()["conversation_id"]
    assert api.say(conversation_id).status_code == 200
    assert_refused(api.say(conversation_id), 503, "BudgetExhausted")


def test_answering_a_proposal_is_a_turn_and_is_capped_too():
    api = Api(user_daily_budget_usd=0.000001)
    conversation_id = api.start().json()["conversation_id"]
    api.say(conversation_id)
    refused = api.http.post(
        f"/conversations/{conversation_id}/actions/any",
        json={"decision": "confirm"},
        headers=AUTH,
    )
    assert_refused(refused, 429, "UserBudgetExhausted")


def test_the_default_caps_are_on():
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert settings.daily_budget_usd is not None
    assert settings.user_daily_budget_usd is not None


# ---- Conversation length ----


def test_a_conversation_ends_at_its_turn_limit():
    api = Api(max_turns_per_conversation=2)
    conversation_id = api.start().json()["conversation_id"]
    assert api.say(conversation_id).status_code == 200
    assert api.say(conversation_id).status_code == 200
    assert_refused(api.say(conversation_id), 409, "ConversationTooLong")
    assert api.start().status_code == 201
