"""Runs trials: one scenario, one fresh customer, one conversation, graded.

    reset world -> snapshot -> customer <-> agent turns -> snapshot -> diff -> state / trajectory / judge

The agent runs in-process (SupportAgent, exactly as the service runs it), against the real shop's agent API
for live runs. A trial passes when every grader passes. A trial that crashes (shop down, a replay cache
miss) is an error: it counts as not passed and is reported separately.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from ..config import AgentConfig
from ..conversation import Conversation
from ..llm import LLMError, LLMProvider
from ..llm.messages import Usage
from ..orchestrator import SupportAgent, TurnResult
from ..tracing import MemoryTraceSink, TurnTrace
from .customer import (
    ChatEntry,
    Customer,
    CustomerStep,
    ScriptedCustomer,
    SimulatedCustomer,
    step_text,
)
from .graders import GradeResult, Trajectory, grade_state, grade_trajectory
from .judge import STANDARD_RUBRIC, Judge
from .scenario import Scenario, fill
from .world import World, WorldFactory, diff, snapshot

log = logging.getLogger(__name__)


@dataclass
class EvalModels:
    """The models behind the simulated customer and the judge (the agent's are in AgentConfig)."""

    customer_model: str = "claude-haiku-5-5"
    judge_model: str = "claude-haiku-5-5"
    use_judge: bool = True


class TurnRecord(BaseModel):
    customer: str
    reply: str
    route: str
    outcome: str
    proposal: str | None = None
    latency_ms: float
    cost_usd: float


class Costs(BaseModel):
    agent_usd: float = 0.0
    customer_usd: float = 0.0
    judge_usd: float = 0.0
    agent_usage: Usage = Usage()
    agent_llm_calls: int = 0
    agent_cached_calls: int = 0
    # Some agent call had no known price: agent_usd is a lower bound.
    incomplete: bool = False

    @property
    def total_usd(self) -> float:
        return self.agent_usd + self.customer_usd + self.judge_usd


class TrialResult(BaseModel):
    scenario: str
    trial: int
    tags: list[str]
    passed: bool
    error: str | None = None
    grades: list[GradeResult] = []
    turns: list[TurnRecord] = []
    transcript: str = ""
    costs: Costs = Costs()
    duration_s: float = 0.0
    traces: list[TurnTrace] = []

    def grade(self, name: str) -> GradeResult | None:
        return next((g for g in self.grades if g.grader == name), None)


@dataclass
class _Conversation:
    """The state of one running conversation, as the harness sees it."""

    chat: list[ChatEntry] = field(default_factory=list[ChatEntry])
    records: list[TurnRecord] = field(default_factory=list[TurnRecord])
    traces: list[TurnTrace] = field(default_factory=list[TurnTrace])
    annotated: list[str] = field(default_factory=list[str])


async def run_trial(
    scenario: Scenario,
    trial: int,
    *,
    worlds: WorldFactory,
    agent_llm: LLMProvider,
    config: AgentConfig,
    eval_llm: LLMProvider,
    models: EvalModels,
) -> TrialResult:
    started = time.perf_counter()
    result = TrialResult(
        scenario=scenario.id, trial=trial, tags=scenario.tags, passed=False
    )
    customer: Customer | None = None
    judge = Judge(eval_llm, models.judge_model) if models.use_judge else None
    state = _Conversation()
    try:
        world = await worlds.create()
        other = await worlds.create() if scenario.needs_other_customer else None
        unknown = scenario.order_names() - world.orders.keys()
        if unknown:
            raise KeyError(f"unknown seeded orders: {', '.join(sorted(unknown))}")
        other_orders = other.orders if other else None
        spec = scenario.customer
        goal = fill(spec.goal, world.orders, other_orders)
        if spec.script is not None:
            customer = ScriptedCustomer(
                [fill(s, world.orders, other_orders) for s in spec.script]
            )
        else:
            customer = SimulatedCustomer(
                eval_llm,
                models.customer_model,
                persona=spec.persona,
                goal=goal,
                opening=fill(spec.opening, world.orders, other_orders)
                if spec.opening
                else None,
            )

        before = await snapshot(world)
        other_before = await snapshot(other) if other else None
        await _converse(scenario, world, customer, agent_llm, config, state)
        _check_models_answered(state.traces)
        after = await snapshot(world)
        changes = diff(before, after)
        other_changes = (
            diff(other_before, await snapshot(other))
            if other and other_before
            else None
        )

        result.grades.append(
            grade_state(scenario.expect, before, changes, other_changes=other_changes)
        )
        result.grades.append(
            grade_trajectory(
                scenario.expect.trajectory, Trajectory.from_traces(state.traces)
            )
        )
        transcript = "\n".join(state.annotated)
        if judge is not None:
            rubric = [
                fill(r, world.orders, other_orders) for r in scenario.expect.rubric
            ]
            if scenario.expect.standard_rubric:
                rubric += STANDARD_RUBRIC
            result.grades.append(
                await judge.grade(
                    title=scenario.title,
                    goal=goal,
                    transcript=transcript,
                    rubric=rubric,
                )
            )
        result.passed = all(g.passed for g in result.grades)
    except (
        Exception
    ) as exc:  # a crashed trial is reported, not raised: the suite goes on
        log.exception("Trial %s #%d failed to run", scenario.id, trial)
        result.error = f"{type(exc).__name__}: {exc}"
        result.passed = False

    result.turns = state.records
    result.traces = state.traces
    result.transcript = "\n".join(state.annotated)
    result.costs = _costs(state.traces, customer, judge)
    result.duration_s = round(time.perf_counter() - started, 2)
    return result


def _check_models_answered(traces: list[TurnTrace]) -> None:
    """A failed model call (rate limit, outage) makes the agent fall back or escalate, as it should in
    production, but the conversation then says nothing about the agent: an error, not a failure."""
    for trace in traces:
        for span in trace.spans:
            if span.kind == "llm" and span.error:
                raise LLMError(f"turn {trace.turn}, {span.name}: {span.error}")


async def _converse(
    scenario: Scenario,
    world: World,
    customer: Customer,
    agent_llm: LLMProvider,
    config: AgentConfig,
    state: _Conversation,
) -> None:
    sink = MemoryTraceSink()
    clock = world.clock
    agent = SupportAgent(agent_llm, config, sink=sink, clock=clock)
    now = clock()
    conversation = Conversation(uuid.uuid4().hex, world.user_id, now, now)
    async with world.client() as shop:
        for _ in range(scenario.customer.max_turns):
            step = await customer.next_step(state.chat)
            if step.kind == "end":
                break
            pending = conversation.pending_action
            started = time.perf_counter()
            if step.kind in ("confirm", "decline") and pending is not None:
                turn = await agent.decide(
                    conversation, shop, pending.id, step.kind == "confirm"
                )
            else:
                if step.kind in ("confirm", "decline"):
                    # A button press with nothing pending: say it in words instead.
                    step = CustomerStep(
                        "message",
                        "Yes, go ahead." if step.kind == "confirm" else "No, thanks.",
                    )
                turn = await agent.handle_message(conversation, shop, step.text)
            latency = (time.perf_counter() - started) * 1000
            _record(state, step, turn, latency)


def _record(
    state: _Conversation, step: CustomerStep, turn: TurnResult, latency_ms: float
) -> None:
    proposal = turn.pending_action["summary"] if turn.pending_action else None
    customer_text = step_text(step)
    state.chat.append(ChatEntry("customer", customer_text))
    state.chat.append(ChatEntry("agent", turn.reply, proposal))
    state.traces.append(turn.trace)
    state.records.append(
        TurnRecord(
            customer=customer_text,
            reply=turn.reply,
            route=turn.route,
            outcome=turn.outcome,
            proposal=proposal,
            latency_ms=round(latency_ms, 1),
            cost_usd=turn.trace.totals.cost_usd,
        )
    )
    state.annotated.append(f"Customer: {customer_text}")
    for note in _annotations(turn.trace):
        state.annotated.append(f"[{note}]")
    state.annotated.append(f"Assistant: {turn.reply}")
    if proposal:
        state.annotated.append(
            f"[Proposal awaiting the customer's confirmation: {proposal}]"
        )


def _annotations(trace: TurnTrace) -> list[str]:
    """What really happened in a turn, for the judge."""
    notes: list[str] = []
    # Reads, so the judge can tell what the agent really checked (a claim to have checked something, or a
    # retraction of a check it did make, shows up against this).
    lookups = [
        _lookup(s.name, s.input, s.error)
        for s in trace.spans
        if s.kind == "tool" and s.name in READ_TOOLS
    ]
    if lookups:
        notes.append("Looked up: " + "; ".join(lookups))
    for span in trace.spans:
        output: dict[str, Any] = span.output if isinstance(span.output, dict) else {}
        if span.kind == "action":
            if output.get("done"):
                notes.append(f"Carried out: {span.name} {_short(output.get('result'))}")
            else:
                notes.append(f"Not carried out: {span.name} ({span.error})")
        elif span.kind == "guard" and not output.get("allowed", True):
            notes.append(
                f"Policy guard blocked a proposed {span.name}: {output.get('rule')}"
            )
        elif span.kind == "escalation" and span.output:
            ticket = output.get("ticket") or {}
            notes.append(
                f"Opened support ticket #{ticket.get('id')} (priority {ticket.get('priority')})"
            )
    return notes


READ_TOOLS = {
    "list_orders",
    "get_order",
    "get_return_eligibility",
    "list_policies",
    "get_policy",
    "list_tickets",
}


def _lookup(name: str, arguments: Any, error: str | None) -> str:
    args = arguments if isinstance(arguments, dict) else {}
    shown = ", ".join(f"{v}" for v in args.values())
    text = f"{name}({shown})"
    return f"{text} -> {error}" if error else text


def _short(value: Any) -> str:
    """The key facts of an action result: ids, statuses, amounts."""
    if not isinstance(value, dict):
        return ""
    facts: list[str] = []
    for key in ("status", "alreadyCancelled", "replayed"):
        if key in value:
            facts.append(f"{key}={value[key]}")
    for key in ("refund", "return"):
        inner = value.get(key)
        if isinstance(inner, dict):
            parts = [
                f"{k}={inner[k]}" for k in ("id", "amount", "status") if k in inner
            ]
            facts.append(f"{key}({', '.join(parts)})")
    return "-> " + ", ".join(facts) if facts else ""


def _costs(
    traces: list[TurnTrace], customer: Customer | None, judge: Judge | None
) -> Costs:
    costs = Costs()
    for trace in traces:
        totals = trace.totals
        costs.agent_usd += totals.cost_usd
        costs.agent_usage = costs.agent_usage + totals.usage
        costs.agent_llm_calls += totals.llm_calls
        costs.agent_cached_calls += totals.cached_llm_calls
        costs.incomplete = costs.incomplete or totals.cost_incomplete
    if isinstance(customer, SimulatedCustomer):
        costs.customer_usd = customer.cost_usd
    if judge is not None:
        costs.judge_usd = judge.cost_usd
    costs.agent_usd = round(costs.agent_usd, 6)
    costs.customer_usd = round(costs.customer_usd, 6)
    costs.judge_usd = round(costs.judge_usd, 6)
    return costs


# ---- A suite ----


@dataclass
class SuiteOptions:
    trials: int = 1
    concurrency: int = 4
    # Stop starting trials once this much has been spent (agent + customer + judge). None: no cap.
    max_cost_usd: float | None = 1.0


async def run_suite(
    scenarios: list[Scenario],
    *,
    worlds: WorldFactory,
    agent_llm: LLMProvider,
    config: AgentConfig,
    eval_llm: LLMProvider,
    models: EvalModels,
    options: SuiteOptions,
    on_result: Callable[[TrialResult], None] | None = None,
) -> tuple[list[TrialResult], int]:
    """Every scenario options.trials times. Returns the results and how many trials were skipped by the cap."""
    semaphore = asyncio.Semaphore(max(1, options.concurrency))
    spent = 0.0
    skipped = 0

    async def one(scenario: Scenario, trial: int) -> TrialResult | None:
        nonlocal spent, skipped
        async with semaphore:
            if options.max_cost_usd is not None and spent >= options.max_cost_usd:
                skipped += 1
                return None
            result = await run_trial(
                scenario,
                trial,
                worlds=worlds,
                agent_llm=agent_llm,
                config=config,
                eval_llm=eval_llm,
                models=models,
            )
            spent += result.costs.total_usd
            if on_result is not None:
                on_result(result)
            return result

    # Trial-major order: with a cost cap, every scenario gets its first trial before any gets a second.
    jobs = [one(s, t) for t in range(1, options.trials + 1) for s in scenarios]
    results = [r for r in await asyncio.gather(*jobs) if r is not None]
    results.sort(key=lambda r: (r.scenario, r.trial))
    return results, skipped
