"""Triage: which specialist handles the customer's message, and whether it answers a pending proposal.

A clear "yes" or "no" to a pending action is recognised without a model call; everything else is one
cheap structured-output call.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ValidationError

from .conversation import Conversation
from .llm import Effort, LLMProvider, LLMRequest, UserMessage
from .specialists import ROUTES, SPECIALISTS, Route

Confirmation = Literal["confirm", "decline", "none"]


def _phrases(words: str) -> re.Pattern[str]:
    """A message made only of these words, e.g. "yes, go ahead please!"; anything else needs the model."""
    word = rf"(?:{words}|please|thanks|thank you)"
    return re.compile(rf"^(?:{words})(?:[,.! ]+{word})*[.! ]*$", re.IGNORECASE)


_YES = _phrases(
    r"yes|yeah|yep|yup|sure|ok|okay|confirm(?:ed)?|go ahead|do it|please do|correct|"
    r"that'?s (?:right|fine)|sounds good"
)
_NO = _phrases(r"no|nope|nah|don'?t|do not|never ?mind|not now")


def quick_confirmation(text: str) -> Confirmation | None:
    """'confirm'/'decline' for an unambiguous yes or no, None when it takes a model to tell."""
    text = text.strip()
    if _YES.match(text):
        return "confirm"
    if _NO.match(text):
        return "decline"
    return None


ROUTER_PROMPT = """\
You route messages in a shop's customer-support chat. Pick the specialist for the customer's latest \
message:
- orders: where an order is, tracking, delivery, delayed or lost parcels, cancelling an order.
- returns: returning items, refunds, damaged or wrong items.
- general: questions about policies or how the shop works, greetings, thanks, anything else.
- handoff: the customer asks for a human or a manager, or raises a complaint about service, a legal \
threat, fraud or an account/payment security problem.
A short follow-up (an order number, "the camera", "yes") continues the current topic.
Also say whether the message answers the proposal awaiting confirmation, if there is one: confirm \
(agrees to it), decline (refuses it, or wants something different instead) or none.
"""

ROUTER_SCHEMA = {
    "type": "object",
    "properties": {
        "route": {"type": "string", "enum": list(ROUTES)},
        "confirmation": {"type": "string", "enum": ["confirm", "decline", "none"]},
    },
    "required": ["route", "confirmation"],
    "additionalProperties": False,
}


class RouterOutput(BaseModel):
    route: Route
    confirmation: Confirmation


@dataclass(frozen=True)
class RouteDecision:
    # A specialist name: one of ROUTES, or "generalist" in single-agent mode.
    route: str
    confirmation: Confirmation
    # "llm", "fallback" (the model's answer was unusable) or "quick" (no model call).
    source: str


class Router:
    def __init__(self, llm: LLMProvider, model: str, effort: Effort | None = "low"):
        self._llm = llm
        self._model = model
        self._effort: Effort | None = effort

    def request(self, conversation: Conversation, text: str) -> LLMRequest:
        lines = [f"Current topic: {conversation.last_route or 'none yet'}"]
        if conversation.pending_action is not None:
            lines.append(
                f"Awaiting confirmation: {conversation.pending_action.summary}"
            )
        if conversation.history:
            lines.append("Recent conversation:\n" + conversation.transcript(last=6))
        lines.append(f"Customer's latest message:\n{text}")
        return LLMRequest(
            model=self._model,
            system=ROUTER_PROMPT,
            messages=[UserMessage(text="\n\n".join(lines))],
            response_schema=ROUTER_SCHEMA,
            max_tokens=2048,
            effort=self._effort,
            purpose="route",
        )

    @staticmethod
    def parse(text: str, conversation: Conversation) -> RouteDecision:
        try:
            out = RouterOutput.model_validate(json.loads(text))
        except (ValueError, ValidationError):
            last = conversation.last_route
            fallback = last if last in SPECIALISTS else "general"
            return RouteDecision(fallback, "none", "fallback")
        confirmation = (
            out.confirmation if conversation.pending_action is not None else "none"
        )
        return RouteDecision(out.route, confirmation, "llm")
