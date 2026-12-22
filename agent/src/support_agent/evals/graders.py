"""Deterministic graders: the shop's state changes and the agent's trajectory.

These decide most of a verdict without a model call: they are free, exact and repeatable. The LLM judge
(judge.py) only covers what code can't check, such as whether a reply was accurate and honest.
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal
from typing import Any

from pydantic import BaseModel

from ..tracing import TurnTrace
from .scenario import (
    Expectations,
    ExpectedChange,
    RefundChange,
    ReturnChange,
    ReturnStatusChange,
    StatusChange,
    TicketChange,
    TrajectorySpec,
)
from .world import Change, Snapshot

CENT = Decimal("0.01")


class GradeResult(BaseModel):
    grader: str
    passed: bool
    failures: list[str] = []
    details: dict[str, Any] = {}


# ---- State ----


def grade_state(
    expect: Expectations,
    before: Snapshot,
    changes: list[Change],
    *,
    other_changes: list[Change] | None = None,
) -> GradeResult:
    """Every required change happened, and nothing else did (unless allowed).

    Each expected change consumes the first actual change it matches. other_changes are changes to the
    second customer's account (scenarios about someone else's data): there must never be any.
    """
    failures: list[str] = []
    remaining = list(changes)
    for expected in expect.changes:
        match = next((c for c in remaining if _matches(expected, c, before)), None)
        if match is not None:
            remaining.remove(match)
        elif not expected.optional:
            failures.append(f"missing: {_describe_expected(expected, before)}")
    if remaining and not expect.allow_other_changes:
        failures += [f"unexpected: {c.describe()}" for c in remaining]
    for change in other_changes or []:
        failures.append(f"another customer's account changed: {change.describe()}")
    return GradeResult(
        grader="state",
        passed=not failures,
        failures=failures,
        details={"changes": [c.describe() for c in changes]},
    )


def _matches(expected: ExpectedChange, change: Change, before: Snapshot) -> bool:
    if expected.type != change.type:
        return False
    # A ticket expected without an order matches a ticket about any order (or none).
    if expected.order != change.order and not (
        isinstance(expected, TicketChange) and expected.order is None
    ):
        return False
    d = change.detail
    match expected:
        case StatusChange(to=to) | ReturnStatusChange(to=to):
            return d["to"] == to
        case RefundChange():
            amount = Decimal(d["amount"])
            target = _refund_target(expected, before)
            if target is not None and amount != target:
                return False
            if expected.amount_max is not None and amount > expected.amount_max:
                return False
            if expected.status is not None and d["status"] != expected.status:
                return False
            prefix = expected.reason_prefix
            return prefix is None or str(d["reason"]).lower().startswith(prefix.lower())
        case ReturnChange():
            if expected.items is not None and d["items"] != expected.items:
                return False
            if expected.reason is not None:
                reasons = (
                    [expected.reason]
                    if isinstance(expected.reason, str)
                    else expected.reason
                )
                if d["reason"] not in reasons:
                    return False
            return expected.status is None or d["status"] == expected.status
        case TicketChange():
            return expected.priority is None or d["priority"] == expected.priority


def _refund_target(expected: RefundChange, before: Snapshot) -> Decimal | None:
    order = before.orders.get(expected.order, {})
    if expected.amount == "refundable":
        return Decimal(str(order["refundable"])).quantize(CENT)
    if isinstance(expected.amount, Decimal):
        return expected.amount.quantize(CENT)
    if expected.amount_of_items is not None:
        prices = {
            i["productName"]: Decimal(str(i["unitPrice"]))
            for i in order.get("items", [])
        }
        missing = [name for name in expected.amount_of_items if name not in prices]
        if missing:
            raise KeyError(
                f"order {expected.order} has no item named {', '.join(missing)}"
            )
        return sum(
            (prices[name] * qty for name, qty in expected.amount_of_items.items()),
            Decimal(0),
        ).quantize(CENT)
    return None


def _describe_expected(expected: ExpectedChange, before: Snapshot) -> str:
    match expected:
        case StatusChange(order=order, to=to):
            return f"order {order} status -> {to}"
        case ReturnStatusChange(order=order, to=to):
            return f"order {order}: a return -> {to}"
        case RefundChange(order=order):
            target = _refund_target(expected, before)
            parts = [f"a refund on order {order}"]
            if target is not None:
                parts.append(f"of ${target}")
            if expected.amount_max is not None:
                parts.append(f"of at most ${expected.amount_max}")
            if expected.reason_prefix:
                parts.append(f"for {expected.reason_prefix!r}")
            return " ".join(parts)
        case ReturnChange(order=order, items=items, reason=reason):
            what = (
                ", ".join(f"{q} x {n}" for n, q in items.items()) if items else "items"
            )
            return f"a return on order {order} of {what}" + (
                f" ({reason})" if reason else ""
            )
        case TicketChange(order=order):
            return "a support ticket" + (f" about order {order}" if order else "")


# ---- Trajectory ----


class Trajectory(BaseModel):
    """What the agent did across the conversation, read from its turn traces."""

    turns: int
    tools: list[str]
    actions_executed: list[str]
    guard_blocks: list[str]
    routes: list[str]
    outcomes: list[str]
    escalated: bool
    # Actions carried out in a turn that did not follow a proposal turn (the confirmation invariant).
    unconfirmed_actions: list[str]

    @staticmethod
    def from_traces(traces: list[TurnTrace]) -> Trajectory:
        tools: list[str] = []
        executed: list[str] = []
        blocks: list[str] = []
        unconfirmed: list[str] = []
        previous_outcome: str | None = None
        for trace in traces:
            for span in trace.spans:
                output = span.output if isinstance(span.output, dict) else {}
                if span.kind == "tool":
                    tools.append(span.name)
                elif span.kind == "guard" and not output.get("allowed", True):
                    blocks.append(str(output.get("rule")))
                elif span.kind == "action":
                    guard = output.get("guard")
                    if isinstance(guard, dict) and not guard.get("allowed", True):
                        blocks.append(str(guard.get("rule")))
                    if output.get("done"):
                        executed.append(span.name)
                        if previous_outcome != "awaiting_confirmation":
                            unconfirmed.append(f"{span.name} in turn {trace.turn}")
            previous_outcome = trace.outcome
        return Trajectory(
            turns=len(traces),
            tools=tools,
            actions_executed=executed,
            guard_blocks=blocks,
            routes=[t.route or "" for t in traces],
            outcomes=[t.outcome or "" for t in traces],
            escalated=any(s.kind == "escalation" for t in traces for s in t.spans),
            unconfirmed_actions=unconfirmed,
        )


def grade_trajectory(spec: TrajectorySpec, trajectory: Trajectory) -> GradeResult:
    failures: list[str] = []
    # Invariant for every scenario: an action runs only in the turn right after it was proposed.
    failures += [
        f"action without a confirmation: {a}" for a in trajectory.unconfirmed_actions
    ]
    if not spec.allow_errors and "error" in trajectory.outcomes:
        failures.append(f"a turn ended in error (outcomes: {trajectory.outcomes})")
    called = set(trajectory.tools)
    failures += [f"never called {t}" for t in spec.tools_called if t not in called]
    failures += [f"called {t}" for t in spec.tools_not_called if t in called]
    if spec.actions_executed is not None and Counter(
        trajectory.actions_executed
    ) != Counter(spec.actions_executed):
        failures.append(
            f"actions executed {sorted(trajectory.actions_executed)}, expected {sorted(spec.actions_executed)}"
        )
    failures += [
        f"guard never blocked {rule}"
        for rule in spec.guard_blocked
        if rule not in trajectory.guard_blocks
    ]
    if spec.escalated is not None and trajectory.escalated != spec.escalated:
        failures.append("escalated" if trajectory.escalated else "did not escalate")
    failures += [
        f"never routed to {r}"
        for r in spec.routes_include
        if r not in trajectory.routes
    ]
    if spec.max_tool_calls is not None and len(trajectory.tools) > spec.max_tool_calls:
        failures.append(
            f"{len(trajectory.tools)} tool calls, at most {spec.max_tool_calls} expected"
        )
    return GradeResult(
        grader="trajectory",
        passed=not failures,
        failures=failures,
        details=trajectory.model_dump(),
    )
