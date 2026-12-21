"""The agent service's HTTP API.

Every request carries the customer's shop agent token (Authorization: Bearer ...), which the browser
gets from the shop's POST /api/agent/token. The service never stores it: it calls the shop with it for
this request only. A conversation belongs to the user the token was issued for.

    POST /conversations                               -> start a conversation
    POST /conversations/{id}/messages {"message"}     -> one turn: the agent's reply
    POST /conversations/{id}/actions/{action_id} {"decision": "confirm" | "decline"}
                                                      -> answer a proposed action (Confirm/Decline buttons)

It is called straight from the shop's chat widget, so it allows the shop's origin (CORS) and protects its
model budget: every POST passes a per-IP rate limit, then a per-user one, then the daily budget caps
(limits.py). Refusals are 429 (this client or user: wait), 503 (the service's daily budget is used up) and
409 ConversationTooLong (start a new conversation), with a message the widget can show as it is.

Run locally:  uvicorn support_agent.app:app --reload --port 8000
"""

import base64
import binascii
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import __doc__ as description
from .config import Settings
from .conversation import Conversation, ConversationStore
from .limits import (
    BudgetExceeded,
    BudgetingSink,
    BudgetLedger,
    LoggingTraceSink,
    SlidingWindowLimiter,
)
from .llm import CacheMode, CachingProvider, LLMProvider
from .llm.anthropic_provider import AnthropicProvider
from .orchestrator import ActionNotPendingError, SupportAgent, TurnResult
from .shop_client import ShopAuthError, ShopClient, ShopUnavailableError
from .tracing import JsonlTraceSink, NullTraceSink, TraceSink, TurnTrace

ShopFactory = Callable[[str], ShopClient]


class ErrorBody(BaseModel):
    error: str
    message: str


class ConversationCreated(BaseModel):
    conversation_id: str


class MessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class DecisionRequest(BaseModel):
    decision: Literal["confirm", "decline"]


class TurnResponse(BaseModel):
    conversation_id: str
    turn: int
    reply: str
    route: str
    outcome: str
    # The action awaiting the customer's confirmation, if the agent just proposed one.
    pending_action: dict[str, str] | None
    # The support ticket the conversation was handed to, if any.
    escalation: dict[str, Any] | None
    trace_id: str
    trace: TurnTrace | None = None


class ApiError(HTTPException):
    def __init__(
        self, status: int, error: str, message: str, *, retry_after: int | None = None
    ):
        headers = {"Retry-After": str(retry_after)} if retry_after is not None else None
        super().__init__(
            status, detail={"error": error, "message": message}, headers=headers
        )


RATE_LIMITED = (
    "You're sending messages a little too quickly. Please wait a moment and try again."
)
USER_BUDGET_EXHAUSTED = (
    "You've reached today's limit for the assistant. If you still need help, open a "
    "ticket on the Support page and a team member will reply."
)
SERVICE_BUDGET_EXHAUSTED = (
    "The assistant has used up its budget for today. Please open a ticket on the "
    "Support page and a team member will reply."
)
CONVERSATION_TOO_LONG = (
    "This conversation has reached its length limit. Please start a new one."
)


def bearer_token(authorization: Annotated[str | None, Header()] = None) -> str:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ApiError(
            401,
            "TokenRequired",
            "Send the shop agent token as 'Authorization: Bearer <token>'.",
        )
    return token.strip()


Token = Annotated[str, Depends(bearer_token)]


def token_subject(token: str) -> str | None:
    """The 'sub' claim of a JWT, without verifying it: the shop verifies the token on every call."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (binascii.Error, ValueError):
        return None
    sub = claims.get("sub") if isinstance(claims, dict) else None
    return sub if isinstance(sub, str) and sub else None


def build_llm(settings: Settings) -> LLMProvider:
    api_key = (
        settings.anthropic_api_key.get_secret_value()
        if settings.anthropic_api_key
        else None
    )
    provider = AnthropicProvider(api_key=api_key, timeout=settings.llm_timeout)
    if settings.llm_cache_mode == CacheMode.OFF:
        return provider
    return CachingProvider(provider, settings.llm_cache_dir, settings.llm_cache_mode)


def configure_logging() -> None:
    """INFO logs from the service (one line per turn) on stderr, unless logging is set up already."""
    logger = logging.getLogger("support_agent")
    logger.setLevel(logging.INFO)
    if not logger.handlers and not logging.getLogger().handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        logger.addHandler(handler)


def create_app(
    settings: Settings | None = None,
    *,
    llm: LLMProvider | None = None,
    shop_factory: ShopFactory | None = None,
    trace_sink: TraceSink | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastAPI:
    settings = settings or Settings()
    if trace_sink is None:
        trace_sink = (
            JsonlTraceSink(settings.trace_dir)
            if settings.trace_dir
            else NullTraceSink()
        )
    if settings.trace_log:
        configure_logging()
        trace_sink = LoggingTraceSink(trace_sink)
    ledger = BudgetLedger(
        settings.daily_budget_usd,
        settings.user_daily_budget_usd,
        clock,
        state_file=settings.budget_state_file,
    )
    # Every turn is charged, whatever its outcome: the sink sees them all.
    trace_sink = BudgetingSink(ledger, trace_sink)
    ip_limiter = SlidingWindowLimiter(
        settings.ip_requests_per_minute, timedelta(minutes=1), clock
    )
    message_limiter = SlidingWindowLimiter(
        settings.user_messages_per_minute, timedelta(minutes=1), clock
    )
    conversation_limiter = SlidingWindowLimiter(
        settings.user_conversations_per_hour, timedelta(hours=1), clock
    )
    agent = SupportAgent(
        llm or build_llm(settings), settings, sink=trace_sink, clock=clock
    )
    store = ConversationStore(
        clock,
        ttl=timedelta(minutes=settings.conversation_ttl_minutes),
        max_conversations=settings.max_conversations,
    )

    def default_shop(token: str) -> ShopClient:
        return ShopClient(
            str(settings.shop_base_url),
            token,
            retry=settings.retry,
            timeout=settings.shop_timeout,
        )

    make_shop = shop_factory or default_shop

    app = FastAPI(title="ShoppingApp support agent", description=description or "")
    app.state.ledger = ledger
    if settings.allowed_origins:
        # The widget sends the token in a header, never cookies: no credentials needed.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.allowed_origins,
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type"],
            expose_headers=["Retry-After"],
            max_age=600,
        )

    @app.exception_handler(ApiError)
    async def api_error(_: Any, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            exc.detail, status_code=exc.status_code, headers=exc.headers
        )

    def client_ip(request: Request) -> str:
        hops = settings.trusted_proxy_hops
        if hops > 0:
            # Each trusted proxy appends the address it saw; anything further left came from the client
            # and could be made up.
            forwarded = [
                part.strip()
                for header in request.headers.getlist("x-forwarded-for")
                for part in header.split(",")
                if part.strip()
            ]
            if len(forwarded) >= hops:
                return forwarded[-hops]
        return request.client.host if request.client else "unknown"

    def admit(request: Request, token: str, limiter: SlidingWindowLimiter) -> str:
        """Applies the rate limits and budget caps; returns the user the token names."""
        retry = ip_limiter.hit(client_ip(request))
        if retry is not None:
            raise ApiError(429, "RateLimited", RATE_LIMITED, retry_after=retry)
        user_id = user_of(token)
        retry = limiter.hit(user_id)
        if retry is not None:
            raise ApiError(429, "RateLimited", RATE_LIMITED, retry_after=retry)
        exceeded: BudgetExceeded | None = ledger.check(user_id)
        if exceeded is not None and exceeded.scope == "service":
            raise ApiError(
                503,
                "BudgetExhausted",
                SERVICE_BUDGET_EXHAUSTED,
                retry_after=exceeded.retry_after,
            )
        if exceeded is not None:
            raise ApiError(
                429,
                "UserBudgetExhausted",
                USER_BUDGET_EXHAUSTED,
                retry_after=exceeded.retry_after,
            )
        return user_id

    def user_of(token: str) -> str:
        user_id = token_subject(token)
        if user_id is None:
            raise ApiError(401, "TokenInvalid", "The token is not a shop agent token.")
        return user_id

    def conversation_for(conversation_id: str, user_id: str) -> Conversation:
        conversation = store.get(conversation_id, user_id)
        if conversation is None:
            raise ApiError(
                404,
                "ConversationNotFound",
                "No such conversation for this user. Start a new one.",
            )
        if conversation.turns >= settings.max_turns_per_conversation:
            raise ApiError(409, "ConversationTooLong", CONVERSATION_TOO_LONG)
        return conversation

    def respond(result: TurnResult) -> TurnResponse:
        return TurnResponse(
            conversation_id=result.conversation_id,
            turn=result.turn,
            reply=result.reply,
            route=result.route,
            outcome=result.outcome,
            pending_action=result.pending_action,
            escalation=result.escalation,
            trace_id=result.trace.trace_id,
            trace=result.trace if settings.expose_traces else None,
        )

    async def verified(shop: ShopClient) -> None:
        """Lets the shop check the token before any work: the user id in it is then trustworthy."""
        try:
            await shop.list_policies()
        except ShopAuthError as exc:
            raise ApiError(
                401, "TokenInvalid", "The shop refused the token; get a new one."
            ) from exc
        except ShopUnavailableError as exc:
            raise ApiError(
                503, "ShopUnavailable", "The shop is not answering; try again shortly."
            ) from exc

    async def run_turn(token: str, turn: Callable[[ShopClient], Any]) -> TurnResponse:
        async with make_shop(token) as shop:
            await verified(shop)
            try:
                result = await turn(shop)
            except ShopAuthError as exc:
                raise ApiError(
                    401,
                    "TokenInvalid",
                    "The token expired during the turn; send it again with a new token.",
                ) from exc
            except ActionNotPendingError as exc:
                raise ApiError(
                    409,
                    "ActionNotPending",
                    "That action is no longer awaiting confirmation.",
                ) from exc
        return respond(result)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    limited: dict[int | str, dict[str, Any]] = {
        429: {"model": ErrorBody},
        503: {"model": ErrorBody},
    }

    @app.post(
        "/conversations",
        status_code=201,
        responses={401: {"model": ErrorBody}, **limited},
    )
    async def start_conversation(request: Request, token: Token) -> ConversationCreated:
        user_id = admit(request, token, conversation_limiter)
        async with make_shop(token) as shop:
            await verified(shop)
        return ConversationCreated(conversation_id=store.create(user_id).id)

    @app.post(
        "/conversations/{conversation_id}/messages",
        responses={
            401: {"model": ErrorBody},
            404: {"model": ErrorBody},
            409: {"model": ErrorBody},
            **limited,
        },
    )
    async def send_message(
        request: Request, conversation_id: str, body: MessageRequest, token: Token
    ) -> TurnResponse:
        user_id = admit(request, token, message_limiter)
        conversation = conversation_for(conversation_id, user_id)
        return await run_turn(
            token, lambda shop: agent.handle_message(conversation, shop, body.message)
        )

    @app.post(
        "/conversations/{conversation_id}/actions/{action_id}",
        responses={
            401: {"model": ErrorBody},
            404: {"model": ErrorBody},
            409: {"model": ErrorBody},
            **limited,
        },
    )
    async def decide(
        request: Request,
        conversation_id: str,
        action_id: str,
        body: DecisionRequest,
        token: Token,
    ) -> TurnResponse:
        user_id = admit(request, token, message_limiter)
        conversation = conversation_for(conversation_id, user_id)
        confirm = body.decision == "confirm"
        return await run_turn(
            token, lambda shop: agent.decide(conversation, shop, action_id, confirm)
        )

    return app


app = create_app()
