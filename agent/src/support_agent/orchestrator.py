"""One customer turn, start to finish.

    message -> [pending action? confirm / decline it] -> router -> specialist tool loop -> reply

* The router picks a specialist (multi) or the generalist does everything (single).
* A pending action is settled first: a confirmed action is checked by the guard again on fresh data and
  carried out by code, with the key chosen when it was proposed; the specialist is told the outcome.
* The specialist loops model -> tools -> model until it answers, within max_steps_per_turn.
* Escalation: the model can call escalate_to_human; the turn escalates by itself when the specialist runs
  out of steps, keeps proposing actions the guard blocks, or the model is unavailable.
* Every turn produces a TurnTrace, written to the trace sink.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from . import guard
from .actions import ACTION_KINDS, parse_args, perform_action, prepare_action
from .config import AgentConfig
from .conversation import Conversation, HistoryEntry, PendingAction
from .llm import (
    AssistantMessage,
    CacheMissError,
    LLMError,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    Message,
    ToolResultsMessage,
    UserMessage,
)
from .llm.pricing import cost_usd
from .router import Confirmation, RouteDecision, Router, quick_confirmation
from .shop_client import (
    JsonObject,
    ShopApiError,
    ShopAuthError,
    ShopClient,
    ShopUnavailableError,
)
from .specialists import GENERALIST, SPECIALISTS, Specialist
from .tools import ToolRunner
from .tracing import NullTraceSink, Outcome, Tracer, TraceSink, TurnTrace, compact_json

log = logging.getLogger(__name__)

StopKind = Literal["done", "refusal", "step_limit", "guard_limit"]

ESCALATED_REPLY = (
    "I'm sorry, I couldn't sort this out myself, so I've passed it to our support team "
    "(ticket #{ticket}). A team member will get back to you."
)
SHOP_DOWN_REPLY = (
    "Sorry, I can't reach our order system right now. Please try again in a minute."
)
LLM_DOWN_REPLY = "Sorry, I'm having trouble answering right now."
REFUSAL_REPLY = (
    "Sorry, I can't help with that here. I can help with your orders, deliveries, returns and "
    "refunds, or pass you to a team member."
)
EMPTY_REPLY = "Sorry, could you tell me a bit more about what you need?"
CONFIRM_TEXT = "Yes, go ahead."
DECLINE_TEXT = "No, don't do that."


class ActionNotPendingError(Exception):
    """The action the customer answered is not (or no longer) the one awaiting confirmation."""


@dataclass
class TurnResult:
    conversation_id: str
    turn: int
    reply: str
    route: str
    outcome: Outcome
    pending_action: dict[str, str] | None
    escalation: JsonObject | None
    trace: TurnTrace


class SupportAgent:
    def __init__(
        self,
        llm: LLMProvider,
        config: AgentConfig,
        *,
        sink: TraceSink | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self._llm = llm
        self._config = config
        self._sink = sink or NullTraceSink()
        self._clock = clock
        self._router = Router(llm, config.router_model, config.router_effort)

    async def handle_message(
        self, conversation: Conversation, shop: ShopClient, text: str
    ) -> TurnResult:
        async with conversation.lock:
            return await self._turn(conversation, shop, text, None)

    async def decide(
        self,
        conversation: Conversation,
        shop: ShopClient,
        action_id: str,
        confirm: bool,
    ) -> TurnResult:
        """The customer pressed Confirm or Decline on a proposed action."""
        async with conversation.lock:
            pending = conversation.pending_action
            if pending is None or pending.id != action_id:
                raise ActionNotPendingError(action_id)
            text, decision = (
                (CONFIRM_TEXT, "confirm") if confirm else (DECLINE_TEXT, "decline")
            )
            return await self._turn(conversation, shop, text, decision)

    # ---- The turn ----

    async def _turn(
        self,
        conversation: Conversation,
        shop: ShopClient,
        text: str,
        decision: Confirmation | None,
    ) -> TurnResult:
        conversation.turns += 1
        tracer = Tracer(
            TurnTrace(
                conversation_id=conversation.id,
                user_id=conversation.user_id,
                turn=conversation.turns,
                started_at=self._clock(),
                config=self._trace_config(),
                user_message=text,
            ),
            self._clock,
        )
        runner = ToolRunner(
            shop, conversation, tracer, self._config.guard_enabled, current_message=text
        )
        pending_before = conversation.pending_action
        escalated_before = conversation.escalation is not None
        route = conversation.last_route or "general"
        outcome: Outcome = "answered"

        try:
            routed = await self._route(conversation, text, decision, tracer)
            route = routed.route
            notes: list[str] = []
            pending = conversation.pending_action
            if pending is not None:
                # Answered or not, a proposal lives for one turn: a later "yes" must not act on it.
                conversation.pending_action = None
                if routed.confirmation == "confirm":
                    note, done = await self._execute(pending, shop, tracer)
                    notes.append(note)
                    outcome = "action_completed" if done else "answered"
                elif routed.confirmation == "decline":
                    notes.append(
                        f"The customer declined the proposal ({pending.summary}). Nothing was done."
                    )
                else:
                    notes.append(
                        f"The customer did not answer the earlier proposal ({pending.summary}). It was "
                        "dropped and nothing was done; propose it again only if they still want it."
                    )

            specialist = SPECIALISTS[route]
            reply, stop = await self._run_specialist(
                specialist, conversation, text, notes, runner, tracer
            )
            if stop in ("step_limit", "guard_limit"):
                conversation.pending_action = None
                reason = (
                    "The assistant could not resolve this within its step limit."
                    if stop == "step_limit"
                    else "The assistant's proposals were repeatedly blocked by policy."
                )
                escalated = await runner.escalate(reason)
                reply = ESCALATED_REPLY.format(ticket=escalated["ticket"]["id"])
            elif stop == "refusal":
                reply = REFUSAL_REPLY
            reply = reply or EMPTY_REPLY
        except ShopAuthError:
            # The token expired mid-turn: undo the turn so the client can repeat it with a new token.
            conversation.turns -= 1
            conversation.pending_action = pending_before
            self._write(tracer, route, None, "error")
            raise
        except ShopUnavailableError as exc:
            log.warning("Shop unavailable: %s", exc)
            reply, outcome = SHOP_DOWN_REPLY, "error"
            # Keep the proposal so the customer can confirm again: its fixed key makes a retry safe.
            conversation.pending_action = conversation.pending_action or pending_before
        except CacheMissError:
            raise  # replay runs must fail loudly
        except LLMError as exc:
            log.error("LLM failed: %s", exc)
            reply, outcome = await self._fallback_escalation(runner, tracer, exc)

        if outcome == "error":
            pass
        elif conversation.pending_action is not None:
            outcome = "awaiting_confirmation"
        elif conversation.escalation is not None and not escalated_before:
            outcome = "escalated"

        conversation.history.append(HistoryEntry("user", text))
        conversation.history.append(
            HistoryEntry("assistant", reply, lookups=self._lookups(tracer))
        )
        conversation.last_route = route
        conversation.updated_at = self._clock()
        trace = self._write(tracer, route, reply, outcome)
        return TurnResult(
            conversation_id=conversation.id,
            turn=conversation.turns,
            reply=reply,
            route=route,
            outcome=outcome,
            pending_action=conversation.pending_action.public()
            if conversation.pending_action
            else None,
            escalation=conversation.escalation,
            trace=trace,
        )

    async def _route(
        self,
        conversation: Conversation,
        text: str,
        decision: Confirmation | None,
        tracer: Tracer,
    ) -> RouteDecision:
        pending = conversation.pending_action
        single = self._config.orchestration == "single"
        current = GENERALIST.name if single else (conversation.last_route or "general")

        quick = decision or (quick_confirmation(text) if pending is not None else None)
        if quick is not None and pending is not None:
            routed = RouteDecision(current, quick, "quick")
        elif single and pending is None:
            routed = RouteDecision(GENERALIST.name, "none", "single")
        else:
            try:
                response = await self._call_llm(
                    self._router.request(conversation, text), tracer
                )
                routed = Router.parse(response.text, conversation)
            except CacheMissError:
                raise
            except LLMError as exc:
                log.warning("Router failed, keeping the current topic: %s", exc)
                routed = RouteDecision(current, "none", "fallback")
            if single:
                routed = RouteDecision(
                    GENERALIST.name, routed.confirmation, routed.source
                )

        with tracer.span("route", routed.route, input={"text": text}) as span:
            span.output = {
                "route": routed.route,
                "confirmation": routed.confirmation,
                "source": routed.source,
            }
        return routed

    async def _run_specialist(
        self,
        specialist: Specialist,
        conversation: Conversation,
        text: str,
        notes: list[str],
        runner: ToolRunner,
        tracer: Tracer,
    ) -> tuple[str, StopKind]:
        history = self._history_window(conversation)
        context = [f"Today's date (UTC): {self._clock():%Y-%m-%d}."]
        context += self._earlier_lookups(history)
        context += notes
        # Apart from the fixed prompt, so that a new turn still finds that prompt in the provider's cache.
        turn_context = "About this turn:\n" + "\n".join(f"- {n}" for n in context)
        messages: list[Message] = [
            *(
                UserMessage(text=e.text)
                if e.role == "user"
                else AssistantMessage(text=e.text)
                for e in history
            ),
            UserMessage(text=text),
        ]

        for _ in range(self._config.max_steps_per_turn):
            request = LLMRequest(
                model=self._config.specialist_model,
                system=specialist.system_prompt,
                turn_context=turn_context,
                messages=messages,
                tools=specialist.tools,
                max_tokens=self._config.specialist_max_tokens,
                effort=self._config.specialist_effort,
                purpose=f"specialist:{specialist.name}",
            )
            response = await self._call_llm(request, tracer)
            if response.stop_reason == "refusal":
                return "", "refusal"
            messages.append(response.as_message())
            if not response.tool_calls:
                return response.text, "done"
            results = [await runner.run(call) for call in response.tool_calls]
            messages.append(ToolResultsMessage(results=results))
            if runner.guard_blocks >= self._config.max_guard_blocks_per_turn:
                return "", "guard_limit"
        return "", "step_limit"

    async def _execute(
        self, pending: PendingAction, shop: ShopClient, tracer: Tracer
    ) -> tuple[str, bool]:
        """Carries out a confirmed action. Returns the note for the specialist and whether it was done."""
        args = parse_args(pending.kind, pending.arguments)
        with tracer.span("action", pending.kind, input=pending.arguments) as span:
            try:
                prepared = await prepare_action(pending.kind, args, shop)
                if self._config.guard_enabled:
                    verdict = guard.check(prepared)
                    if not verdict.allowed:
                        span.output = {"done": False, "guard": verdict.to_dict()}
                        span.error = verdict.rule
                        note = (
                            f"The customer confirmed ({pending.summary}) but it can no "
                            f"longer be done: {verdict.message}"
                        )
                        return note, False
                result = await perform_action(args, shop, pending.idempotency_key)
            except ShopAuthError:
                raise
            except ShopApiError as exc:
                span.output = {
                    "done": False,
                    "error": exc.error,
                    "message": exc.message,
                }
                span.error = exc.error
                note = (
                    f"The customer confirmed ({pending.summary}) but the shop refused it: "
                    f"{exc.error}: {exc.message}"
                )
                return note, False
            span.output = {"done": True, "result": result}
        note = (
            f"The customer confirmed and it was carried out: {pending.summary} "
            f"Result: {compact_json(result)}. Tell the customer the outcome."
        )
        return note, True

    async def _fallback_escalation(
        self, runner: ToolRunner, tracer: Tracer, exc: Exception
    ) -> tuple[str, Outcome]:
        with tracer.span("error", "llm_unavailable") as span:
            span.error = str(exc)
        try:
            escalated = await runner.escalate(
                "The assistant was unavailable during this conversation."
            )
        except ShopAuthError:
            raise
        except (ShopApiError, ShopUnavailableError):
            return LLM_DOWN_REPLY + " Please try again in a minute.", "error"
        return (
            LLM_DOWN_REPLY
            + f" I've passed your conversation to our support team (ticket #{escalated['ticket']['id']}).",
            "escalated",
        )

    async def _call_llm(self, request: LLMRequest, tracer: Tracer) -> LLMResponse:
        with tracer.span(
            "llm",
            request.purpose,
            input={
                "model": request.model,
                "effort": request.effort,
                "messages": len(request.messages),
            },
        ) as span:
            response = await self._llm.complete(request)
            span.output = {
                "text": response.text,
                "tool_calls": [c.model_dump() for c in response.tool_calls],
                "stop_reason": response.stop_reason,
            }
            span.usage = response.usage
            span.cached = response.cached
            span.cost_usd = (
                0.0
                if response.cached
                else cost_usd(response.model or request.model, response.usage)
            )
        return response

    def _history_window(self, conversation: Conversation) -> list[HistoryEntry]:
        entries = conversation.history[-self._config.history_messages :]
        while entries and entries[0].role != "user":
            entries = entries[
                1:
            ]  # the conversation sent to the model starts with the customer
        return entries

    @staticmethod
    def _lookups(tracer: Tracer) -> tuple[str, ...]:
        """The tool calls of this turn, compactly, for the history entry of its reply.

        Action proposals are left out: listed as "based on" they read as if they ran, and whether an
        action was carried out is told to the model separately (the notes of the turn that settles it).
        """
        lookups: list[str] = []
        for span in tracer.trace.spans:
            if span.kind != "tool" or span.name in ACTION_KINDS:
                continue
            args = compact_json(span.input) if span.input else ""
            failed = f" (failed: {span.error})" if span.error else ""
            lookups.append(f"{span.name} {args}".rstrip() + failed)
        return tuple(lookups)

    @staticmethod
    def _earlier_lookups(history: list[HistoryEntry]) -> list[str]:
        """Tells the model which tool calls lay behind the earlier replies it sees.

        History carries text only, so without this a specialist (often a different one than before)
        reads a reply quoting a ticket or a tracking event, finds no tool result for it and wrongly
        "corrects" a statement that was true.
        """
        lines = []
        for entry in history:
            if entry.role == "assistant" and entry.lookups:
                start = entry.text if len(entry.text) <= 60 else entry.text[:57] + "..."
                lines.append(
                    f'  - before the reply "{start}": {"; ".join(entry.lookups)}'
                )
        if not lines:
            return []
        return [
            "Earlier replies in this conversation were based on these tool calls (made by you or "
            "another assistant; their results are not shown again):\n"
            + "\n".join(lines)
            + "\n  These lookups really happened: never say that you or the assistant before you had "
            "not looked something up. If you need details that are not in the conversation, or doubt "
            "an earlier reply, call the tool again; correct an earlier reply only when a fresh result "
            "contradicts it."
        ]

    def _trace_config(self) -> dict[str, Any]:
        # Only the agent's own settings: never the service settings (secrets, URLs) of a Settings instance.
        agent = self._config.model_dump(
            mode="json", include=set(AgentConfig.model_fields)
        )
        return {"provider": self._llm.name, **agent}

    def _write(
        self, tracer: Tracer, route: str, reply: str | None, outcome: Outcome
    ) -> TurnTrace:
        trace = tracer.trace
        trace.route, trace.reply, trace.outcome = route, reply, outcome
        tracer.finish()
        try:
            self._sink.write(trace)
        except OSError:
            log.exception("Could not write trace %s", trace.trace_id)
        return trace
