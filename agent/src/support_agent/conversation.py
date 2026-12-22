"""Conversations: what the agent remembers between a customer's messages.

Kept in memory (one process, Phase 3). A conversation belongs to the user whose token created it; the
token itself is never stored, the browser sends a fresh one with every message.
"""

from __future__ import annotations

import asyncio
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from .actions import ActionKind
from .shop_client import JsonObject, new_idempotency_key


@dataclass
class PendingAction:
    """An action the guard allowed, waiting for the customer to confirm it."""

    kind: ActionKind
    arguments: dict[str, Any]
    summary: str
    idempotency_key: str = field(default_factory=new_idempotency_key)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    def public(self) -> dict[str, str]:
        return {"id": self.id, "kind": self.kind, "summary": self.summary}


@dataclass
class HistoryEntry:
    role: Literal["user", "assistant"]
    text: str
    # For an assistant reply: the tool calls made in its turn, compactly ("get_order {"order_id":3}").
    # Their results are not kept, but a later turn (maybe another specialist) must know they happened.
    lookups: tuple[str, ...] = ()


@dataclass
class Conversation:
    id: str
    user_id: str
    created_at: datetime
    updated_at: datetime
    history: list[HistoryEntry] = field(default_factory=list[HistoryEntry])
    turns: int = 0
    last_route: str | None = None
    pending_action: PendingAction | None = None
    # The support ticket this conversation was escalated to: at most one per conversation.
    escalation: JsonObject | None = None
    escalation_key: str = field(default_factory=new_idempotency_key)
    # One turn at a time per conversation (a double-sent message must not run two turns at once).
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    def transcript(self, last: int = 10) -> str:
        return "\n".join(
            f"{'Customer' if e.role == 'user' else 'Agent'}: {e.text}"
            for e in self.history[-last:]
        )


class ConversationStore:
    """In-memory conversations, dropped after ttl without activity or when there are too many."""

    def __init__(
        self,
        clock: Callable[[], datetime],
        *,
        ttl: timedelta = timedelta(hours=2),
        max_conversations: int = 1000,
    ):
        self._clock = clock
        self._ttl = ttl
        self._max = max_conversations
        self._items: OrderedDict[str, Conversation] = OrderedDict()

    def create(self, user_id: str) -> Conversation:
        self._evict()
        now = self._clock()
        conversation = Conversation(uuid.uuid4().hex, user_id, now, now)
        self._items[conversation.id] = conversation
        while len(self._items) > self._max:
            self._items.popitem(last=False)
        return conversation

    def get(self, conversation_id: str, user_id: str) -> Conversation | None:
        """The conversation, if it exists and belongs to this user (anyone else's is 'not found')."""
        self._evict()
        conversation = self._items.get(conversation_id)
        if conversation is None or conversation.user_id != user_id:
            return None
        self._items.move_to_end(conversation_id)
        return conversation

    def _evict(self) -> None:
        cutoff = self._clock() - self._ttl
        stale = [k for k, c in self._items.items() if c.updated_at < cutoff]
        for key in stale:
            del self._items[key]
