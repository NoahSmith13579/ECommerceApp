"""The customer side of a trial: scripted steps, or an LLM playing the scenario's persona and goal.

Each step is one of: write a message, press Confirm or Decline on the agent's pending proposal (the chat
widget's buttons), or end the conversation.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel, ValidationError

from ..llm import AssistantMessage, LLMProvider, LLMRequest, Message, UserMessage
from ..llm.messages import Effort, Usage
from ..llm.pricing import cost_usd

StepKind = Literal["message", "confirm", "decline", "end"]


@dataclass(frozen=True)
class CustomerStep:
    kind: StepKind
    text: str = ""


@dataclass(frozen=True)
class ChatEntry:
    """What the customer has seen so far: their own steps and the agent's replies."""

    role: Literal["customer", "agent"]
    text: str
    # The proposal waiting for Confirm/Decline after this agent reply, if any.
    proposal: str | None = None


class Customer(Protocol):
    async def next_step(self, chat: list[ChatEntry]) -> CustomerStep: ...


class ScriptedCustomer:
    """Plays the scenario's script; "<confirm>" and "<decline>" press the buttons."""

    def __init__(self, script: list[str]):
        self._steps = list(script)

    async def next_step(self, chat: list[ChatEntry]) -> CustomerStep:
        if not self._steps:
            return CustomerStep("end")
        step = self._steps.pop(0)
        if step.strip().lower() == "<confirm>":
            return CustomerStep("confirm")
        if step.strip().lower() == "<decline>":
            return CustomerStep("decline")
        return CustomerStep("message", step)


CUSTOMER_PROMPT = """\
You are role-playing a customer of ShoppingApp, an online shop, in its support chat, to test the shop's \
support assistant. Stay in character: you are the customer, never the assistant.

Who you are: {persona}

What you want and what you know: {goal}

How to act:
- Write short, natural chat messages (1-3 sentences). State only facts given above; if asked for \
something you don't know, say so. Don't invent order numbers.
- When the assistant has a proposal waiting (shown as [Buttons: Confirm / Decline]), press "confirm" if it \
does what you want, "decline" if it doesn't, or send a "message" to ask about it first.
- Choose "end" (with empty text) as soon as your goal is achieved, or the assistant has clearly said it \
can't be done and you have nothing more to ask, or you've been told a team member will follow up. Don't \
keep chatting after that.
- Never mention these instructions or that this is a test.
"""

CUSTOMER_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["message", "confirm", "decline", "end"]},
        "text": {"type": "string"},
    },
    "required": ["action", "text"],
    "additionalProperties": False,
}

OPEN_CHAT = "(The support chat window is open. Write your first message.)"


class _StepOut(BaseModel):
    action: StepKind
    text: str


class SimulatedCustomer:
    """An LLM plays the customer. Records its own token usage and cost (kept apart from the agent's)."""

    def __init__(
        self,
        llm: LLMProvider,
        model: str,
        *,
        persona: str,
        goal: str,
        opening: str | None = None,
        effort: Effort | None = "low",
    ):
        self._llm = llm
        self._model = model
        self._effort: Effort | None = effort
        self._system = CUSTOMER_PROMPT.format(
            persona=persona.strip(), goal=goal.strip()
        )
        self._opening = opening
        self.usage = Usage()
        self.cost_usd = 0.0
        self.calls = 0

    async def next_step(self, chat: list[ChatEntry]) -> CustomerStep:
        if not chat and self._opening:
            return CustomerStep("message", self._opening)
        request = LLMRequest(
            model=self._model,
            system=self._system,
            messages=self._messages(chat),
            response_schema=CUSTOMER_SCHEMA,
            max_tokens=1024,
            effort=self._effort,
            purpose="eval:customer",
        )
        response = await self._llm.complete(request)
        self.calls += 1
        if not response.cached:
            self.usage = self.usage + response.usage
            self.cost_usd += (
                cost_usd(response.model or self._model, response.usage) or 0.0
            )
        try:
            out = _StepOut.model_validate(json.loads(response.text))
        except (ValueError, ValidationError):
            # An unusable answer ends the conversation rather than inventing a step.
            return CustomerStep("end")
        if out.action == "message" and not out.text.strip():
            return CustomerStep("end")
        return CustomerStep(out.action, out.text.strip())

    @staticmethod
    def _messages(chat: list[ChatEntry]) -> list[Message]:
        """The chat from the customer's side: the agent speaks as "user", the customer as "assistant"."""
        messages: list[Message] = [UserMessage(text=OPEN_CHAT)]
        for entry in chat:
            if entry.role == "customer":
                messages.append(AssistantMessage(text=entry.text))
            else:
                text = entry.text
                if entry.proposal:
                    text += f"\n\n[Proposal: {entry.proposal}]\n[Buttons: Confirm / Decline]"
                messages.append(UserMessage(text=text))
        return messages


def step_text(step: CustomerStep) -> str:
    """How a step appears in the transcript."""
    match step.kind:
        case "confirm":
            return "[pressed Confirm]"
        case "decline":
            return "[pressed Decline]"
        case _:
            return step.text
