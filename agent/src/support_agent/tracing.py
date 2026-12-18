"""Per-turn traces: what the agent did for one customer message, step by step, and what it cost.

A TurnTrace holds spans in the order they happened: the routing decision, every LLM call (tokens, cost,
cache hit), every tool call (arguments and result), every guard verdict, the action executed and any
escalation. Traces are written as JSON lines, one per turn, for debugging now and eval grading later.
Agent tokens never go into a trace.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from .llm.messages import Usage

SpanKind = Literal["route", "llm", "tool", "guard", "action", "escalation", "error"]
Outcome = Literal[
    "answered", "awaiting_confirmation", "action_completed", "escalated", "error"
]


class Span(BaseModel):
    kind: SpanKind
    name: str
    started_at: datetime
    duration_ms: float = 0.0
    input: Any = None
    output: Any = None
    error: str | None = None
    usage: Usage | None = None
    cost_usd: float | None = None
    cached: bool = False


class TurnTotals(BaseModel):
    llm_calls: int = 0
    cached_llm_calls: int = 0
    tool_calls: int = 0
    guard_blocks: int = 0
    usage: Usage = Usage()
    cost_usd: float = 0.0
    # True when some LLM call had no known price, so cost_usd is a lower bound.
    cost_incomplete: bool = False


class TurnTrace(BaseModel):
    trace_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    conversation_id: str
    user_id: str
    turn: int
    started_at: datetime
    duration_ms: float = 0.0
    config: dict[str, Any] = {}
    user_message: str
    route: str | None = None
    reply: str | None = None
    outcome: Outcome | None = None
    spans: list[Span] = []
    totals: TurnTotals = TurnTotals()

    def finish(self) -> None:
        totals = TurnTotals()
        for span in self.spans:
            if span.kind == "llm":
                totals.llm_calls += 1
                totals.cached_llm_calls += span.cached
                if span.usage is not None and not span.cached:
                    totals.usage = totals.usage + span.usage
                if span.cost_usd is None and not span.cached:
                    totals.cost_incomplete = True
                totals.cost_usd += span.cost_usd or 0.0
            elif span.kind == "tool":
                totals.tool_calls += 1
            elif span.kind == "guard" and isinstance(span.output, dict):
                totals.guard_blocks += not span.output.get("allowed", True)
        totals.cost_usd = round(totals.cost_usd, 8)
        self.totals = totals


class SpanScope:
    """Times a span and records an exception that escapes it (the exception still propagates)."""

    def __init__(self, span: Span):
        self.span = span
        self._start = 0.0

    def __enter__(self) -> Span:
        self._start = time.perf_counter()
        return self.span

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.span.duration_ms = round((time.perf_counter() - self._start) * 1000, 2)
        if exc is not None and self.span.error is None:
            self.span.error = f"{type(exc).__name__}: {exc}"


class Tracer:
    """Builds one TurnTrace."""

    def __init__(self, trace: TurnTrace, clock: Callable[[], datetime]):
        self.trace = trace
        self._clock = clock
        self._start = time.perf_counter()

    def span(self, kind: SpanKind, name: str, input: Any = None) -> SpanScope:
        span = Span(kind=kind, name=name, started_at=self._clock(), input=input)
        self.trace.spans.append(span)
        return SpanScope(span)

    def finish(self) -> TurnTrace:
        self.trace.duration_ms = round((time.perf_counter() - self._start) * 1000, 2)
        self.trace.finish()
        return self.trace


class TraceSink(Protocol):
    def write(self, trace: TurnTrace) -> None: ...


class JsonlTraceSink:
    """Appends each trace as one JSON line to <directory>/traces-<YYYY-MM-DD>.jsonl."""

    def __init__(self, directory: Path):
        self._directory = directory

    def write(self, trace: TurnTrace) -> None:
        self._directory.mkdir(parents=True, exist_ok=True)
        path = self._directory / f"traces-{trace.started_at:%Y-%m-%d}.jsonl"
        with path.open("a", encoding="utf-8") as f:
            f.write(trace.model_dump_json() + "\n")


class MemoryTraceSink:
    def __init__(self) -> None:
        self.traces: list[TurnTrace] = []

    def write(self, trace: TurnTrace) -> None:
        self.traces.append(trace)


class NullTraceSink:
    def write(self, trace: TurnTrace) -> None:
        pass


def compact_json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, default=str)
